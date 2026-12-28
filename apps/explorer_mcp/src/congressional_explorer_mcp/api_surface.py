"""Closed-world capability surface manifest for Congress Explorer MCP.

Every public MCP tool, exposed HTTP route, internal worker RPC method, and
deliberately unexposed capability is accounted for here so silent drift fails a
test instead of shipping undocumented tools or unguarded routes.
"""
from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Literal

from . import ARCHIVE_SEARCH_TOOLS, TOOL_NAMES

ADMIN_ROUTE_PREFIX = '/admin/'
_HTTP_ROUTE_RE = re.compile(r'^(GET|POST|PUT|PATCH|DELETE|OPTIONS) /')
_STANDARD_HTTP_METHODS = frozenset({'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'})
MIN_RATIONALE_LENGTH = 20


@dataclass(frozen=True, slots=True)
class ToolCapability:
    """One public MCP tool declared by Congress Explorer MCP."""

    name: str
    profile: Literal['local', 'archive_search']
    backing: str
    summary: str
    read_only: bool = True


LOCAL_TOOL_CAPABILITIES: Mapping[str, ToolCapability] = MappingProxyType({
    'get_overview': ToolCapability(
        name='get_overview',
        profile='local',
        backing='worker.overview',
        summary='Compact capabilities, table names, limits, and discovery selectors.',
    ),
    'get_dataset_status': ToolCapability(
        name='get_dataset_status',
        profile='local',
        backing='worker.dataset_status',
        summary='Selected release publication metadata, observed coverage bounds, and gaps.',
    ),
    'get_dataset_info': ToolCapability(
        name='get_dataset_info',
        profile='local',
        backing='worker.dataset_info',
        summary='Tables, entity keys, relationships, controls, and parameterized SQL recipes.',
    ),
    'search_documents': ToolCapability(
        name='search_documents',
        profile='local',
        backing='worker.search_documents',
        summary='Metadata and entity-key search across archived congressional documents.',
    ),
    'get_document': ToolCapability(
        name='get_document',
        profile='local',
        backing='worker.get_document',
        summary='Document summary, sources, recoveries, page metadata, selected text, or verified body text.',
    ),
    'get_documents': ToolCapability(
        name='get_documents',
        profile='local',
        backing='server.get_documents',
        summary='Bounded batch of up to ten release-bound document reads with independent errors and paging.',
    ),
    'search_entities': ToolCapability(
        name='search_entities',
        profile='local',
        backing='worker.search_entities',
        summary='Text and exact scalar filter search across published phase 2 entity tables.',
    ),
    'get_entity': ToolCapability(
        name='get_entity',
        profile='local',
        backing='worker.get_entity',
        summary='Read one entity by published primary key (detail, summary, or selected fields) or its documents.',
    ),
    'query_sql': ToolCapability(
        name='query_sql',
        profile='local',
        backing='worker.query_sql',
        summary='Read-only parameterized DuckDB SELECT over the pinned Parquet tables.',
    ),
    'get_bill_actions': ToolCapability(
        name='get_bill_actions',
        profile='local',
        backing='worker.get_bill_actions',
        summary='Chronological bill actions with literal local times and collection coverage.',
    ),
    'get_roll_calls': ToolCapability(
        name='get_roll_calls',
        profile='local',
        backing='worker.get_roll_calls',
        summary='Recorded House and Senate roll-call totals and bill references.',
    ),
    'get_member_ballots': ToolCapability(
        name='get_member_ballots',
        profile='local',
        backing='worker.get_member_ballots',
        summary='Individual member roll-call ballots preserving upstream member_key and literal positions.',
    ),
    'get_activity': ToolCapability(
        name='get_activity',
        profile='local',
        backing='worker.get_activity',
        summary='Dated legislative activity feed across bill actions, roll calls, nominations, and hearings.',
    ),
    'run_research_query': ToolCapability(
        name='run_research_query',
        profile='local',
        backing='worker.run_research_query',
        summary='Named composite read-only research recipes including organization dossiers and accountability churn.',
    ),
    'resolve_entity': ToolCapability(
        name='resolve_entity',
        profile='local',
        backing='server.resolve_entity',
        summary='Resolve a person, organization, agency, or witness across federal registries via SpicyEntities (publishable-only).',
    ),
    'get_entity_relationships': ToolCapability(
        name='get_entity_relationships',
        profile='local',
        backing='server.get_entity_relationships',
        summary='Query publishable SpicyEntities standing relationships (testified_representing, former_official_of, appointed_to, ultimate_parent, connected_organization, etc.).',
    ),
    'get_witness_disclosures': ToolCapability(
        name='get_witness_disclosures',
        profile='local',
        backing='server.get_witness_disclosures',
        summary='Query verified public House Rule XI federal grant, foreign government payment, and career disclosures for witnesses.',
    ),
    'get_transcript': ToolCapability(
        name='get_transcript',
        profile='local',
        backing='server.get_transcript',
        summary='Discover and read release-bound official transcripts, committee transcripts, and retained captions.',
    ),
    'get_hearing_bundle': ToolCapability(
        name='get_hearing_bundle',
        profile='local',
        backing='worker.get_hearing_bundle',
        summary='Bounded hearing dossier uniting meeting, witnesses, testimony, transcripts, recordings, and coverage.',
    ),
    'resolve_citation': ToolCapability(
        name='resolve_citation',
        profile='local',
        backing='passage_reader.resolve_passage',
        summary='Reopen an exact release-bound PDF/text passage, witness statement, or caption cue by citation.',
    ),
})

ARCHIVE_SEARCH_TOOL_CAPABILITIES: Mapping[str, ToolCapability] = MappingProxyType({
    'docs_health': ToolCapability(
        name='docs_health',
        profile='archive_search',
        backing='GET /v1/health',
        summary='Check configured SpicyEngine archive document search health, mode, and indexed count.',
    ),
    'search_docs': ToolCapability(
        name='search_docs',
        profile='archive_search',
        backing='POST /v1/search',
        summary='Search congressional archive documents via the configured SpicyEngine origin.',
    ),
    'read_section': ToolCapability(
        name='read_section',
        profile='archive_search',
        backing='GET /v1/section',
        summary='Read an archived page or section at an exact URL returned by search_docs.',
    ),
})

# Authoritative tool-name sets derived from the manifest above.
MANIFEST_LOCAL_TOOLS: frozenset[str] = frozenset(LOCAL_TOOL_CAPABILITIES)
MANIFEST_ARCHIVE_SEARCH_TOOLS: frozenset[str] = frozenset(ARCHIVE_SEARCH_TOOL_CAPABILITIES)
MANIFEST_ALL_TOOLS: frozenset[str] = MANIFEST_LOCAL_TOOLS | MANIFEST_ARCHIVE_SEARCH_TOOLS

# Upstream SpicyEngine routes wrapped by the hosted archive-search profile (`archive_search.py`).
WRAPPED_ARCHIVE_SEARCH_ROUTES: Mapping[str, str] = MappingProxyType({
    'GET /v1/health': 'docs_health',
    'POST /v1/search': 'search_docs',
    'GET /v1/section': 'read_section',
})

# Opaque upstream SpicyEngine target paths permitted inside `archive_search.py:section_path`
# (always accessed indirectly via `read_section`, never exposed as raw URL fetch tools).
OPAQUE_ARCHIVE_SEARCH_TARGETS: Mapping[str, str] = MappingProxyType({
    'GET /page': (
        'Opaque SpicyEngine section target path accepted by archive_search.section_path; must pass through '
        'read_section so release_id matching and the 128 KiB byte cap stay enforced.'
    ),
    'GET /v1/record': (
        'Opaque SpicyEngine record target path accepted by archive_search.section_path; must pass through '
        'read_section so release_id matching and the 128 KiB byte cap stay enforced.'
    ),
})

# Authoritative upstream SpicyEngine public routes intentionally EXCLUDED from
# Congress Explorer's `archive_search.py` wrapper. Accounting for them explicitly
# prevents silent drift when comparing against upstream SpicyEngine's route table.
EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES: Mapping[str, str] = MappingProxyType({
    'GET /': 'Upstream SpicyEngine HTML browser search shell; outside Congress Explorer JSON MCP tools.',
    'GET /assets/app.css': 'Upstream SpicyEngine static browser stylesheet; not a Congress Explorer MCP API.',
    'GET /assets/app.js': 'Upstream SpicyEngine static browser client script; not a Congress Explorer MCP API.',
    'GET /assets/reader.js': 'Upstream SpicyEngine browser pagination script; not a Congress Explorer MCP API.',
    'GET /passage': (
        'Upstream SpicyEngine passage target path not yet whitelisted by archive_search.section_path '
        '(which currently allows page? and v1/record? only); intentionally excluded until supported.'
    ),
    'GET /v1/catalogs': (
        'Upstream SpicyEngine browser catalog/facet descriptors; Congress Explorer exposes release metadata '
        'through get_dataset_status and get_dataset_info instead.'
    ),
    'POST /v1/facets': 'Upstream SpicyEngine interactive facet counter for browser UI; outside read-only search_docs.',
    'POST /v1/search/interpreted': 'Optional upstream query-planner route not called by Congress Explorer search_docs.',
    'POST /v1/concepts/lookup': 'Optional upstream Atlas vocabulary lookup not part of Congress Explorer archive search.',
    'POST /v1/concepts/related': 'Optional upstream Atlas vocabulary navigation route not part of Congress Explorer search.',
})

# HTTP routes served directly by the stateless FastMCP HTTP app (`cli.py:serve(..., stateless_http=True)`).
SERVER_HTTP_ROUTES: Mapping[str, str] = MappingProxyType({
    'GET /ready': 'readiness_probe',
    'POST /mcp': 'mcp_transport',
    'DELETE /mcp': 'mcp_transport',
})

# Additional routes accepted at the Cloudflare Worker gateway (`cloudflare/src/gateway.ts`)
# rather than served by the stateless FastMCP container itself.
GATEWAY_ONLY_HTTP_ROUTES: Mapping[str, str] = MappingProxyType({
    'GET /': 'gateway_discovery',
    'GET /mcp': 'gateway_mcp_proxy',
    'OPTIONS /mcp': 'gateway_cors_preflight',
    'POST /v1/resolve': 'gateway_edge_r2',
    'OPTIONS /v1/resolve': 'gateway_cors_preflight',
    'POST /v1/graph/neighbors': 'gateway_edge_r2',
    'OPTIONS /v1/graph/neighbors': 'gateway_cors_preflight',
    'POST /v1/graph/paths': 'gateway_edge_r2',
    'OPTIONS /v1/graph/paths': 'gateway_cors_preflight',
    'POST /v1/graph/macro': 'gateway_edge_r2',
    'OPTIONS /v1/graph/macro': 'gateway_cors_preflight',
    'POST /v1/search': 'gateway_edge_r2',
    'OPTIONS /v1/search': 'gateway_cors_preflight',
})

GATEWAY_HTTP_ROUTES: Mapping[str, str] = MappingProxyType({
    **GATEWAY_ONLY_HTTP_ROUTES,
    **SERVER_HTTP_ROUTES,
})

EXPOSED_HTTP_ROUTES: Mapping[str, str] = GATEWAY_HTTP_ROUTES

# HTTP routes deliberately NOT exposed as MCP tools (server + gateway transport/lifecycle routes).
# Every entry requires a substantive rationale because silence reads as drift.
UNEXPOSED_ROUTES: Mapping[str, str] = MappingProxyType({
    'GET /': (
        'Cloudflare Worker discovery JSON naming /mcp and the active publication pointer; '
        'MCP clients inspect release identity through get_dataset_status.'
    ),
    'GET /ready': (
        'Infrastructure readiness probe that warms DuckDB Parquet footers before serving traffic; '
        'operational lifecycle check rather than a research tool.'
    ),
    'POST /mcp': (
        'Stateless Streamable HTTP JSON-RPC transport carrying MCP protocol frames rather than an application tool.'
    ),
    'GET /mcp': (
        'Accepted by Cloudflare gateway for transport forwarding; stateless FastMCP container returns 405 because '
        'stateless Streamable HTTP serves POST and DELETE only.'
    ),
    'DELETE /mcp': (
        'Stateless Streamable HTTP session teardown route served by FastMCP rather than an application research tool.'
    ),
    'OPTIONS /mcp': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for approved browser origins; '
        'never forwarded to the FastMCP container.'
    ),
    'POST /v1/resolve': (
        'Cloudflare Worker R2-Range exact-key resolution route over sharded FSEK0002 manifests '
        '(with clean container fallback when R2 artifacts are absent); not an MCP tool.'
    ),
    'OPTIONS /v1/resolve': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for /v1/resolve; '
        'never forwarded to the FastMCP container.'
    ),
    'POST /v1/graph/neighbors': (
        'Cloudflare Worker R2-Range csr-v2 and FSGX0001 bounded neighbor traversal route '
        '(with clean container fallback when R2 artifacts are absent); not an MCP tool.'
    ),
    'OPTIONS /v1/graph/neighbors': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for /v1/graph/neighbors; '
        'never forwarded to the FastMCP container.'
    ),
    'POST /v1/graph/paths': (
        'Cloudflare Worker R2-Range csr-v2 and FSGX0001 cycle-guarded path search route '
        '(with clean container fallback when R2 artifacts are absent); not an MCP tool.'
    ),
    'OPTIONS /v1/graph/paths': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for /v1/graph/paths; '
        'never forwarded to the FastMCP container.'
    ),
    'POST /v1/graph/macro': (
        'Cloudflare Worker 0 B WASM FSMA0001 macro-atlas summary route '
        '(with clean container fallback when R2 artifacts are absent); not an MCP tool.'
    ),
    'OPTIONS /v1/graph/macro': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for /v1/graph/macro; '
        'never forwarded to the FastMCP container.'
    ),
    'OPTIONS /v1/search': (
        'CORS preflight handler served directly in the Cloudflare Worker gateway for /v1/search; '
        'never forwarded to the FastMCP container.'
    ),
    **OPAQUE_ARCHIVE_SEARCH_TARGETS,
})

# Worker IPC methods dispatched from server/passage_reader that back a public MCP tool directly.
WRAPPED_WORKER_METHODS: Mapping[str, str] = MappingProxyType({
    'overview': 'get_overview',
    'dataset_status': 'get_dataset_status',
    'dataset_info': 'get_dataset_info',
    'search_documents': 'search_documents',
    'get_document': 'get_document',
    'search_entities': 'search_entities',
    'get_entity': 'get_entity',
    'query_sql': 'query_sql',
    'get_bill_actions': 'get_bill_actions',
    'get_roll_calls': 'get_roll_calls',
    'get_member_ballots': 'get_member_ballots',
    'get_activity': 'get_activity',
    'run_research_query': 'run_research_query',
    'get_hearing_bundle': 'get_hearing_bundle',
})

# Internal worker IPC methods deliberately NOT exposed directly as MCP tools.
UNEXPOSED_WORKER_METHODS: Mapping[str, str] = MappingProxyType({
    'warm': (
        'Lifecycle warm-up priming Parquet footers and ballot buckets for /ready and --warm startup; '
        'not a user-facing research query.'
    ),
    'transcript_inventory': (
        'Internal hearing transcript discovery helper composed behind get_transcript and resolve_citation '
        'so callers use one consistent transcript tool.'
    ),
    'caption_resource_page': (
        'Internal HLS playlist segment pager invoked by caption_reader with a server-resolved target; '
        'public tools must never accept raw playlist URLs or body hashes.'
    ),
    'caption_source_target': (
        'Internal caption root resolver used only by resolve_citation after validating release-bound citation provenance.'
    ),
    'document_body_target': (
        'Internal body custody resolver returning saved_body hashes and archive origins for verified reading '
        'behind get_document, get_documents, and resolve_citation.'
    ),
    'indexed_document_text': (
        'Internal prebuilt text-index fast path invoked transparently by get_document(section="text") '
        'when a release includes a text index.'
    ),
    'indexed_caption_text': (
        'Internal prebuilt text-index fast path invoked transparently by get_transcript for retained captions '
        'when a release includes a text index.'
    ),
    'resolve_index_citation': (
        'Internal prebuilt index citation verifier invoked behind resolve_citation so release_id and SHA-256 checks '
        'remain mandatory.'
    ),
})

# Operator-only CLI commands deliberately excluded from the read-only MCP tool surface.
UNEXPOSED_CLI_CAPABILITIES: Mapping[str, str] = MappingProxyType({
    'cli.prepare': (
        'Downloads, verifies, and pins an immutable archive release on disk; mutates local cache state '
        'and must stay strictly operator-initiated.'
    ),
    'cli.index_text': (
        'Builds or resumes the local corpus full-text index on disk; heavy offline write workflow excluded '
        'from the read-only MCP serving surface.'
    ),
    'cli.config': (
        'Prints host MCP client configuration JSON or TOML; local bootstrap helper rather than a research query.'
    ),
    'cli.inspect': (
        'Prints selected release table counts for shell inspection; MCP clients use get_overview and get_dataset_status.'
    ),
    'cli.check': (
        'Runs end-to-end installation checks against a local data directory; operator verification rather than a tool.'
    ),
})


@dataclass(frozen=True, slots=True)
class SurfaceDrift:
    """Difference between an observed surface and the closed-world manifest."""

    unknown: tuple[str, ...]
    missing: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.unknown and not self.missing


def _is_excluded_route(route: str, exclude_prefixes: tuple[str, ...]) -> bool:
    if not exclude_prefixes:
        return False
    _, _, path = route.partition(' ')
    candidate = path or route
    return any(candidate.startswith(prefix) for prefix in exclude_prefixes)


def diff_surface(
    observed: Iterable[str],
    accounted: Iterable[str],
    *,
    exclude_prefixes: tuple[str, ...] = (),
) -> SurfaceDrift:
    """Compare observed capability/route identifiers against the manifest set."""
    accounted_set = set(accounted)
    seen: set[str] = set()
    unknown: list[str] = []
    for item in observed:
        if _is_excluded_route(item, exclude_prefixes):
            continue
        seen.add(item)
        if item not in accounted_set:
            unknown.append(item)
    missing = [item for item in accounted_set if item not in seen]
    return SurfaceDrift(unknown=tuple(sorted(set(unknown))), missing=tuple(sorted(missing)))


def diff_tool_surface(
    registered_tools: Iterable[str],
    *,
    include_archive_search: bool = False,
) -> SurfaceDrift:
    """Compare registered MCP tool names against the expected manifest profile."""
    expected = MANIFEST_ALL_TOOLS if include_archive_search else MANIFEST_LOCAL_TOOLS
    return diff_surface(registered_tools, expected)


def diff_worker_methods(observed_methods: Iterable[str]) -> SurfaceDrift:
    """Compare worker RPC method names against wrapped + intentionally unexposed methods."""
    accounted = set(WRAPPED_WORKER_METHODS) | set(UNEXPOSED_WORKER_METHODS)
    return diff_surface(observed_methods, accounted)


def diff_http_routes(
    observed_routes: Iterable[str],
    *,
    include_gateway_routes: bool = True,
    include_archive_search_upstream: bool = False,
) -> SurfaceDrift:
    """Compare observed public HTTP routes (admin excluded) against the manifest.

    - ``include_gateway_routes=False`` checks the stateless FastMCP container app routes only.
    - ``include_gateway_routes=True`` checks the combined Cloudflare Worker gateway surface.
    - ``include_archive_search_upstream=True`` includes only the upstream SpicyEngine endpoints
      in scope for ``archive_search.py`` (``WRAPPED_ARCHIVE_SEARCH_ROUTES`` + ``OPAQUE_ARCHIVE_SEARCH_TARGETS``).
    """
    accounted = set(SERVER_HTTP_ROUTES)
    if include_gateway_routes:
        accounted |= set(GATEWAY_ONLY_HTTP_ROUTES)
    if include_archive_search_upstream:
        accounted |= set(WRAPPED_ARCHIVE_SEARCH_ROUTES)
        accounted |= set(OPAQUE_ARCHIVE_SEARCH_TARGETS)
    return diff_surface(observed_routes, accounted, exclude_prefixes=(ADMIN_ROUTE_PREFIX,))


def diff_archive_search_upstream_routes(observed_routes: Iterable[str]) -> SurfaceDrift:
    """Compare upstream SpicyEngine routes observed in ``archive_search.py`` against the manifest."""
    accounted = set(WRAPPED_ARCHIVE_SEARCH_ROUTES) | set(OPAQUE_ARCHIVE_SEARCH_TARGETS)
    return diff_surface(observed_routes, accounted, exclude_prefixes=(ADMIN_ROUTE_PREFIX,))


def diff_upstream_spicyengine_surface(observed_upstream_routes: Iterable[str]) -> SurfaceDrift:
    """Compare an authoritative upstream SpicyEngine route list against wrapped, opaque, and excluded sets."""
    accounted = (
        set(WRAPPED_ARCHIVE_SEARCH_ROUTES)
        | set(OPAQUE_ARCHIVE_SEARCH_TARGETS)
        | set(EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES)
    )
    return diff_surface(observed_upstream_routes, accounted, exclude_prefixes=(ADMIN_ROUTE_PREFIX,))


def public_routes_from_openapi(
    document: Mapping[str, Any],
    *,
    admin_prefix: str = ADMIN_ROUTE_PREFIX,
) -> tuple[str, ...]:
    """Extract sorted ``METHOD /path`` public routes from an OpenAPI document, excluding admin routes."""
    paths = document.get('paths') if isinstance(document, Mapping) else None
    if not isinstance(paths, Mapping):
        raise ValueError('OpenAPI document has no `paths` mapping')
    routes: list[str] = []
    for path, operations in paths.items():
        if not isinstance(path, str) or path.startswith(admin_prefix):
            continue
        if not isinstance(operations, Mapping):
            continue
        for method in operations:
            upper = str(method).upper()
            if upper in _STANDARD_HTTP_METHODS:
                routes.append(f'{upper} {path}')
    return tuple(sorted(set(routes)))


def extract_fastmcp_http_routes(
    mcp: Any,
    *,
    mcp_path: str = '/mcp',
    stateless_http: bool = True,
    json_response: bool = True,
) -> tuple[str, ...]:
    """Inspect the real FastMCP Starlette HTTP app route table without seeding synthetic methods.

    Filters out Starlette's synthetic ``HEAD`` method attached to ``GET`` routes and fails closed
    if an unmodeled mount or route without explicit HTTP methods appears.
    """
    app = mcp.http_app(path=mcp_path, stateless_http=stateless_http, json_response=json_response)
    routes: set[str] = set()
    for route in getattr(app, 'routes', ()):
        path = getattr(route, 'path', None)
        methods = getattr(route, 'methods', None)
        if not isinstance(path, str) or not path.startswith('/'):
            raise ValueError(f'Unrecognized FastMCP HTTP route without path: {route!r}')
        if not methods:
            raise ValueError(f'Unrecognized FastMCP HTTP route without explicit methods: {path!r} ({route!r})')
        matched = False
        for method in methods:
            upper = str(method).upper()
            if upper == 'HEAD':
                continue
            if upper not in _STANDARD_HTTP_METHODS:
                raise ValueError(f'Unrecognized HTTP method {upper!r} on FastMCP route {path!r}')
            routes.add(f'{upper} {path}')
            matched = True
        if not matched:
            raise ValueError(f'FastMCP route {path!r} exposed no non-HEAD standard HTTP methods')
    return tuple(sorted(routes))


def extract_archive_search_upstream_routes(source_path: Path | None = None) -> tuple[str, ...]:
    """AST-scan ``archive_search.py`` for every upstream HTTP call and permitted opaque target prefix.

    Fails closed if ``request(...)`` uses a dynamic HTTP method/path or ``section_path`` uses a
    non-literal prefix tuple.
    """
    path = source_path if source_path is not None else Path(__file__).resolve().parent / 'archive_search.py'
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    routes: set[str] = set()
    found_section_guard = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == 'request':
            if len(node.args) < 4:
                raise ValueError(f'Unrecognized archive_search request() call shape at line {node.lineno}')
            method_arg, path_arg = node.args[2], node.args[3]
            if (
                not isinstance(method_arg, ast.Constant)
                or not isinstance(method_arg.value, str)
                or not isinstance(path_arg, ast.Constant)
                or not isinstance(path_arg.value, str)
            ):
                raise ValueError(f'Dynamic upstream route in archive_search.request() at line {node.lineno}')
            routes.add(f'{method_arg.value.upper()} {path_arg.value}')
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == 'path'
            and func.attr == 'startswith'
            and len(node.args) == 1
        ):
            found_section_guard = True
            arg = node.args[0]
            items = arg.elts if isinstance(arg, (ast.Tuple, ast.List)) else [arg]
            for item in items:
                if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
                    raise ValueError(f'Dynamic section_path prefix in archive_search.py at line {node.lineno}')
                target = '/' + item.value.rstrip('?').lstrip('/')
                routes.add(f'GET {target}')
    if not found_section_guard:
        raise ValueError('Could not locate archive_search.section_path prefix guard')
    return tuple(sorted(routes))


_ALLOWED_WORKER_NON_RPC_ATTRS = frozenset({'close'})


def extract_worker_dispatch_methods(source_paths: Iterable[Path] | None = None) -> tuple[str, ...]:
    """AST-scan server and passage_reader for every worker IPC method invoked at runtime.

    Fails closed on dynamic ``call(var, ...)`` / ``worker.call(var, ...)`` invocations (other than
    the single forwarding helper ``async def call(method, query): return await worker.call(method, query)``)
    or unrecognized ``worker.<method>(...)`` calls.
    """
    package_dir = Path(__file__).resolve().parent
    paths = list(source_paths) if source_paths is not None else [
        package_dir / 'server.py',
        package_dir / 'passage_reader.py',
    ]
    methods: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        parents: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent

        def _inside_call_forwarding_wrapper(call_node: ast.AST) -> bool:
            cur: ast.AST | None = call_node
            while cur is not None:
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)) and cur.name == 'call':
                    arg_names = [a.arg for a in cur.args.args]
                    return len(arg_names) >= 2 and arg_names[0] == 'method'
                cur = parents.get(cur)
            return False

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == 'call':
                if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                    raise ValueError(f'Dynamic worker RPC dispatch via call() in {path.name}:{node.lineno}')
                methods.add(node.args[0].value)
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == 'worker':
                if func.attr == 'call':
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        methods.add(node.args[0].value)
                    elif (
                        _inside_call_forwarding_wrapper(node)
                        and node.args
                        and isinstance(node.args[0], ast.Name)
                        and node.args[0].id == 'method'
                    ):
                        continue
                    else:
                        raise ValueError(f'Dynamic worker RPC dispatch via worker.call() in {path.name}:{node.lineno}')
                elif func.attr == 'warm':
                    methods.add('warm')
                elif func.attr in _ALLOWED_WORKER_NON_RPC_ATTRS:
                    continue
                else:
                    raise ValueError(f'Unrecognized worker method call worker.{func.attr}() in {path.name}:{node.lineno}')
    return tuple(sorted(methods))


def extract_cli_commands(cli_path: Path | None = None) -> tuple[str, ...]:
    """AST-scan ``cli.py`` for declared subcommands (``cli.<name>`` excluding ``cli.serve``).

    Fails closed if ``descriptions`` is missing, uses dynamic keys/unpacking, or if any
    ``sub.add_parser(...)`` call registers a command outside the declared ``descriptions`` loop.
    """
    path = cli_path if cli_path is not None else Path(__file__).resolve().parent / 'cli.py'
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    commands: set[str] = set()
    found_descriptions = False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'descriptions' for t in node.targets)
        ):
            found_descriptions = True
            if (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == 'dict'
            ):
                if node.value.args:
                    raise ValueError(f'Positional/dynamic arguments in CLI descriptions at {path.name}:{node.lineno}')
                for kw in node.value.keywords:
                    if kw.arg is None:
                        raise ValueError(f'Dynamic **kwargs in CLI descriptions at {path.name}:{node.lineno}')
                    if kw.arg != 'serve':
                        commands.add(f'cli.{kw.arg}')
            elif isinstance(node.value, ast.Dict):
                for key in node.value.keys:
                    if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                        raise ValueError(f'Dynamic key in CLI descriptions dict at {path.name}:{node.lineno}')
                    if key.value != 'serve':
                        commands.add(f'cli.{key.value}')
            else:
                raise ValueError(f'Unrecognized CLI descriptions assignment at {path.name}:{node.lineno}')
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'add_parser'
        ):
            if not node.args:
                raise ValueError(f'add_parser() without command name at {path.name}:{node.lineno}')
            arg0 = node.args[0]
            is_descriptions_loop_name = (
                isinstance(arg0, ast.Call)
                and isinstance(arg0.func, ast.Attribute)
                and isinstance(arg0.func.value, ast.Name)
                and arg0.func.value.id == 'name'
                and arg0.func.attr == 'replace'
            )
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                normalized = arg0.value.replace('-', '_')
                if normalized != 'serve':
                    commands.add(f'cli.{normalized}')
            elif not is_descriptions_loop_name:
                raise ValueError(f'Unrecognized add_parser() dispatch shape at {path.name}:{node.lineno}')
    if not found_descriptions:
        raise ValueError(f'Could not locate CLI descriptions mapping in {path.name}')
    return tuple(sorted(commands))


def extract_gateway_http_routes(gateway_path: Path | None = None) -> tuple[str, ...]:
    """Extract routes from ``cloudflare/src/gateway.ts``'s single ``GATEWAY_ROUTE_SURFACE`` table.

    Guards against missing/malformed ``GATEWAY_ROUTE_SURFACE`` or ``dispatchGatewayRoute``
    declarations and recognized direct ``url.pathname`` source patterns (literal comparisons,
    ``switch (url.pathname)``, or ``startsWith``/``endsWith``/``match``/``includes``/``search``).
    """
    path = gateway_path if gateway_path is not None else Path(__file__).resolve().parents[2] / 'cloudflare/src/gateway.ts'
    source = path.read_text(encoding='utf-8')

    # Fail closed on any prefix/regex/switch/literal pathname guard bypassing dispatchGatewayRoute.
    if re.search(r'url\.pathname\.(?:startsWith|endsWith|match|includes|search)\s*\(', source):
        raise ValueError('Unmodeled prefix/pattern url.pathname guard detected in gateway.ts')
    if re.search(r'\bswitch\s*\(\s*url\.pathname\s*\)', source):
        raise ValueError('Unmodeled switch(url.pathname) guard detected in gateway.ts')
    extra_literal_paths = re.findall(r'url\.pathname\s*[!=]==?\s*"([^"]+)"', source)
    if extra_literal_paths:
        raise ValueError(f'Unmodeled literal pathname guard(s) in gateway.ts: {", ".join(sorted(set(extra_literal_paths)))}')

    if not re.search(r'dispatchGatewayRoute\s*\(\s*request\.method\s*,\s*url\.pathname\s*\)', source):
        raise ValueError('handleRequest in gateway.ts must route through dispatchGatewayRoute(request.method, url.pathname)')

    surface_match = re.search(
        r'export\s+const\s+GATEWAY_ROUTE_SURFACE(?:\s*:\s*[^=]+)?\s*=\s*\[(?P<body>.*?)\]\s*as\s+const',
        source,
        re.DOTALL,
    )
    if not surface_match:
        raise ValueError('Could not locate GATEWAY_ROUTE_SURFACE array declaration in gateway.ts')
    body = surface_match.group('body')

    entries = re.findall(
        r'\{\s*method\s*:\s*"([A-Z]+)"\s*,\s*path\s*:\s*"([^"]+)"\s*,\s*action\s*:\s*"(discovery|preflight|forward|edge)"',
        body,
    )
    if not entries:
        raise ValueError('GATEWAY_ROUTE_SURFACE in gateway.ts contains no valid route entries')
    routes = {f'{method} {route_path}' for method, route_path, _action in entries}
    return tuple(sorted(routes))


def load_upstream_spicyengine_routes(snapshot_path: Path) -> tuple[str, ...]:
    """Load an independently generated SpicyEngine served-routes JSON snapshot."""
    payload = json.loads(snapshot_path.read_text(encoding='utf-8'))
    raw_routes = payload.get('routes') if isinstance(payload, dict) else None
    if not isinstance(raw_routes, list) or not raw_routes or not all(isinstance(r, str) for r in raw_routes):
        raise ValueError(f'Invalid upstream SpicyEngine route snapshot at {snapshot_path}')
    return tuple(sorted(set(raw_routes)))


def extract_spicyengine_api_surface_routes(api_surface_path: Path) -> tuple[str, ...]:
    """AST-extract ``WRAPPED_ROUTES`` + ``UNWRAPPED_ROUTES`` keys from SpicyEngine's ``web/api_surface.py``."""
    tree = ast.parse(api_surface_path.read_text(encoding='utf-8'), filename=str(api_surface_path))
    routes: set[str] = set()
    found: set[str] = set()
    for node in tree.body:
        target_name: str | None = None
        value: ast.AST | None = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value = node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value = node.value
        if target_name not in {'WRAPPED_ROUTES', 'UNWRAPPED_ROUTES'} or value is None:
            continue
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == 'MappingProxyType'
            and len(value.args) == 1
        ):
            value = value.args[0]
        if not isinstance(value, ast.Dict):
            raise ValueError(f'Expected dict literal for {target_name} in {api_surface_path}')
        found.add(target_name)
        for key in value.keys:
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                raise ValueError(f'Non-literal route key in {target_name} at {api_surface_path}')
            routes.add(key.value)
    if found != {'WRAPPED_ROUTES', 'UNWRAPPED_ROUTES'}:
        raise ValueError(f'Missing expected route tables in {api_surface_path}: found {sorted(found)}')
    return tuple(sorted(routes))


def diff_cli_capabilities(observed_commands: Iterable[str]) -> SurfaceDrift:
    """Compare non-serving CLI commands against ``UNEXPOSED_CLI_CAPABILITIES``."""
    return diff_surface(observed_commands, UNEXPOSED_CLI_CAPABILITIES)


def validate_surface_manifest() -> tuple[str, ...]:
    """Validate internal consistency of the closed-world capability surface manifest."""
    errors: list[str] = []
    if MANIFEST_LOCAL_TOOLS != TOOL_NAMES:
        errors.append(
            f'LOCAL_TOOL_CAPABILITIES disagrees with TOOL_NAMES: '
            f'extra={sorted(MANIFEST_LOCAL_TOOLS - TOOL_NAMES)}, '
            f'missing={sorted(TOOL_NAMES - MANIFEST_LOCAL_TOOLS)}'
        )
    if MANIFEST_ARCHIVE_SEARCH_TOOLS != ARCHIVE_SEARCH_TOOLS:
        errors.append(
            f'ARCHIVE_SEARCH_TOOL_CAPABILITIES disagrees with ARCHIVE_SEARCH_TOOLS: '
            f'extra={sorted(MANIFEST_ARCHIVE_SEARCH_TOOLS - ARCHIVE_SEARCH_TOOLS)}, '
            f'missing={sorted(ARCHIVE_SEARCH_TOOLS - MANIFEST_ARCHIVE_SEARCH_TOOLS)}'
        )
    overlap_tools = MANIFEST_LOCAL_TOOLS & MANIFEST_ARCHIVE_SEARCH_TOOLS
    if overlap_tools:
        errors.append(f'Tools declared in both local and archive_search profiles: {sorted(overlap_tools)}')

    for cap in (*LOCAL_TOOL_CAPABILITIES.values(), *ARCHIVE_SEARCH_TOOL_CAPABILITIES.values()):
        if not cap.read_only:
            errors.append(f'Tool {cap.name!r} must remain read_only=True on Congress Explorer MCP')
        if not cap.summary.strip():
            errors.append(f'Tool {cap.name!r} has an empty summary')

    if set(WRAPPED_ARCHIVE_SEARCH_ROUTES.values()) != MANIFEST_ARCHIVE_SEARCH_TOOLS:
        errors.append('WRAPPED_ARCHIVE_SEARCH_ROUTES values must match ARCHIVE_SEARCH_TOOLS')

    overlap_worker = set(WRAPPED_WORKER_METHODS) & set(UNEXPOSED_WORKER_METHODS)
    if overlap_worker:
        errors.append(f'Worker methods listed as both wrapped and unexposed: {sorted(overlap_worker)}')
    for method, tool_name in WRAPPED_WORKER_METHODS.items():
        if tool_name not in MANIFEST_LOCAL_TOOLS:
            errors.append(f'WRAPPED_WORKER_METHODS[{method!r}] points to unknown tool {tool_name!r}')

    overlap_http = set(SERVER_HTTP_ROUTES) & set(GATEWAY_ONLY_HTTP_ROUTES)
    if overlap_http:
        errors.append(f'HTTP routes listed as both server and gateway-only: {sorted(overlap_http)}')

    overlap_routes = set(WRAPPED_ARCHIVE_SEARCH_ROUTES) & set(UNEXPOSED_ROUTES)
    if overlap_routes:
        errors.append(f'Routes listed as both wrapped and unexposed: {sorted(overlap_routes)}')

    overlap_upstream_excl = (set(WRAPPED_ARCHIVE_SEARCH_ROUTES) | set(OPAQUE_ARCHIVE_SEARCH_TARGETS)) & set(
        EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES
    )
    if overlap_upstream_excl:
        errors.append(f'Upstream routes listed as both supported and excluded: {sorted(overlap_upstream_excl)}')

    for route in (
        *EXPOSED_HTTP_ROUTES,
        *WRAPPED_ARCHIVE_SEARCH_ROUTES,
        *UNEXPOSED_ROUTES,
        *EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES,
    ):
        if not _HTTP_ROUTE_RE.match(route):
            errors.append(f'Route key {route!r} must match "METHOD /path"')

    for group_name, mapping in (
        ('UNEXPOSED_ROUTES', UNEXPOSED_ROUTES),
        ('EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES', EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES),
        ('UNEXPOSED_WORKER_METHODS', UNEXPOSED_WORKER_METHODS),
        ('UNEXPOSED_CLI_CAPABILITIES', UNEXPOSED_CLI_CAPABILITIES),
    ):
        for key, rationale in mapping.items():
            if not isinstance(rationale, str) or len(rationale.strip()) < MIN_RATIONALE_LENGTH:
                errors.append(
                    f'{group_name}[{key!r}] requires a substantive rationale (>= {MIN_RATIONALE_LENGTH} chars)'
                )

    return tuple(errors)

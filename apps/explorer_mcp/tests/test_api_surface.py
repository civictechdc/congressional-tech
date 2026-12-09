"""Closed-world capability surface manifest and drift tests for Congress Explorer MCP."""
import asyncio
from pathlib import Path
import re

from fastmcp import Client
import pytest

from congressional_explorer_mcp import ARCHIVE_SEARCH_TOOLS, TOOL_NAMES
from congressional_explorer_mcp.api_surface import (
    ADMIN_ROUTE_PREFIX,
    EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES,
    EXPOSED_HTTP_ROUTES,
    GATEWAY_HTTP_ROUTES,
    MANIFEST_ALL_TOOLS,
    MANIFEST_ARCHIVE_SEARCH_TOOLS,
    MANIFEST_LOCAL_TOOLS,
    MIN_RATIONALE_LENGTH,
    OPAQUE_ARCHIVE_SEARCH_TARGETS,
    SERVER_HTTP_ROUTES,
    UNEXPOSED_CLI_CAPABILITIES,
    UNEXPOSED_ROUTES,
    UNEXPOSED_WORKER_METHODS,
    WRAPPED_ARCHIVE_SEARCH_ROUTES,
    WRAPPED_WORKER_METHODS,
    diff_archive_search_upstream_routes,
    diff_cli_capabilities,
    diff_http_routes,
    diff_tool_surface,
    diff_upstream_spicyengine_surface,
    diff_worker_methods,
    extract_archive_search_upstream_routes,
    extract_cli_commands,
    extract_fastmcp_http_routes,
    extract_gateway_http_routes,
    extract_spicyengine_api_surface_routes,
    extract_worker_dispatch_methods,
    load_upstream_spicyengine_routes,
    public_routes_from_openapi,
    validate_surface_manifest,
)
from congressional_explorer_mcp.server import create_server


def test_surface_manifest_is_internally_consistent():
    assert validate_surface_manifest() == ()
    assert MANIFEST_LOCAL_TOOLS == TOOL_NAMES
    assert MANIFEST_ARCHIVE_SEARCH_TOOLS == ARCHIVE_SEARCH_TOOLS
    assert 'search_text' not in MANIFEST_ALL_TOOLS
    assert len(MANIFEST_LOCAL_TOOLS) == 20
    assert len(MANIFEST_ALL_TOOLS) == 23


def test_registered_local_and_hosted_tools_and_real_stateless_http_routes_match_manifest(selection):
    async def check(search_origin):
        server = create_server(selection, search_origin=search_origin)
        async with Client(server) as client:
            tools = await client.list_tools()
            names = [tool.name for tool in tools]
            drift = diff_tool_surface(names, include_archive_search=bool(search_origin))
            assert drift.ok, drift
            assert len(names) == len(set(names))
            assert all(tool.annotations and tool.annotations.read_only_hint is True for tool in tools)
            assert all(tool.annotations and tool.annotations.destructive_hint is False for tool in tools)
            return server

    local_server = asyncio.run(check(None))
    hosted_server = asyncio.run(check('https://search.example.test'))

    # Inspect the REAL stateless FastMCP Starlette app route table (POST/DELETE /mcp + GET /ready).
    for server in (local_server, hosted_server):
        routes = extract_fastmcp_http_routes(server, stateless_http=True, json_response=True)
        route_drift = diff_http_routes(routes, include_gateway_routes=False)
        assert route_drift.ok, route_drift
        assert set(routes) == set(SERVER_HTTP_ROUTES)
        assert 'GET /mcp' not in routes
        assert 'OPTIONS /mcp' not in routes


def test_gateway_and_upstream_archive_search_routes_match_manifest(tmp_path):
    gateway_routes = extract_gateway_http_routes()
    gateway_drift = diff_http_routes(gateway_routes, include_gateway_routes=True)
    assert gateway_drift.ok, gateway_drift
    assert set(gateway_routes) == set(GATEWAY_HTTP_ROUTES)

    # Extra literal OR prefix-based pathname guard in gateway.ts fails closed instead of passing silently.
    mutated_gw = tmp_path / 'gateway.ts'
    orig_gw = (Path(__file__).parents[1] / 'cloudflare/src/gateway.ts').read_text(encoding='utf-8')
    mutated_gw.write_text(
        orig_gw + '\nif (url.pathname === "/secret") return new Response("ok");\n',
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='/secret'):
        extract_gateway_http_routes(mutated_gw)

    mutated_prefix_gw = tmp_path / 'gateway_prefix.ts'
    mutated_prefix_gw.write_text(
        orig_gw + '\nif (url.pathname.startsWith("/status/")) return new Response("ok");\n',
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='prefix/pattern'):
        extract_gateway_http_routes(mutated_prefix_gw)

    # Live archive_search.py upstream HTTP calls and section_path prefixes match manifest.
    upstream_routes = extract_archive_search_upstream_routes()
    upstream_drift = diff_archive_search_upstream_routes(upstream_routes)
    assert upstream_drift.ok, upstream_drift
    assert set(upstream_routes) == set(WRAPPED_ARCHIVE_SEARCH_ROUTES) | set(OPAQUE_ARCHIVE_SEARCH_TARGETS)

    # Compare against the independently sourced upstream SpicyEngine route snapshot (NOT Congress's own union!).
    snapshot_path = Path(__file__).resolve().parent / 'fixtures/spicyengine_served_routes.json'
    snapshot_routes = load_upstream_spicyengine_routes(snapshot_path)
    assert 'GET /passage' in EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES
    assert 'GET /v1/catalogs' in EXCLUDED_UPSTREAM_ARCHIVE_SEARCH_ROUTES
    snapshot_drift = diff_upstream_spicyengine_surface(snapshot_routes)
    assert snapshot_drift.ok, snapshot_drift

    # When the sibling SpicyEngine source checkout is present locally, cross-check its real AST route table too.
    for candidate_root in (
        Path(__file__).resolve().parents[4] / 'spicyengine',
        Path(__file__).resolve().parents[4] / 'spicy-stack/spicyengine',
    ):
        sibling_api_surface = candidate_root / 'src/spicyengine/web/api_surface.py'
        if sibling_api_surface.is_file():
            live_spicyengine_routes = extract_spicyengine_api_surface_routes(sibling_api_surface)
            assert live_spicyengine_routes == snapshot_routes
            assert diff_upstream_spicyengine_surface(live_spicyengine_routes).ok
            break

    # Verify AST extraction + drift detector catch a newly added upstream SpicyEngine route.
    synthetic_engine = tmp_path / 'engine_api_surface.py'
    synthetic_engine.write_text(
        "WRAPPED_ROUTES = {'GET /v1/health': {}, 'POST /v1/search': {}, 'GET /v1/section': {}}\n"
        "UNWRAPPED_ROUTES = {'POST /v1/new_endpoint': 'added upstream'}\n",
        encoding='utf-8',
    )
    synthetic_routes = extract_spicyengine_api_surface_routes(synthetic_engine)
    unknown_upstream = diff_upstream_spicyengine_surface(synthetic_routes)
    assert not unknown_upstream.ok
    assert unknown_upstream.unknown == ('POST /v1/new_endpoint',)

    # Dynamic upstream path in archive_search.py fails closed.
    mutated_upstream = tmp_path / 'archive_search.py'
    mutated_upstream.write_text(
        "async def f(ctx, rel, p):\n    return await request(ctx, rel, 'GET', p)\n",
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='Dynamic upstream route'):
        extract_archive_search_upstream_routes(mutated_upstream)


def test_worker_dispatch_and_cli_surfaces_are_closed_world_and_fail_closed(tmp_path):
    observed = extract_worker_dispatch_methods()
    assert 'overview' in observed
    assert 'warm' in observed
    assert 'transcript_inventory' in observed
    assert 'resolve_index_citation' in observed
    drift = diff_worker_methods(observed)
    assert drift.ok, drift
    assert not (set(WRAPPED_WORKER_METHODS) & set(UNEXPOSED_WORKER_METHODS))

    # Direct worker.call('<literal>', ...) is captured cleanly.
    synthetic_lit = tmp_path / 'synthetic_lit.py'
    synthetic_lit.write_text("async def f(worker):\n    return await worker.call('rogue_rpc', {})\n", encoding='utf-8')
    assert extract_worker_dispatch_methods([synthetic_lit]) == ('rogue_rpc',)

    # Dynamic RPC method names or unrecognized worker methods FAIL CLOSED.
    synthetic_dyn = tmp_path / 'synthetic_dyn.py'
    synthetic_dyn.write_text("async def f(worker, m):\n    return await worker.call(m, {})\n", encoding='utf-8')
    with pytest.raises(ValueError, match='Dynamic worker RPC'):
        extract_worker_dispatch_methods([synthetic_dyn])

    synthetic_dyn_call = tmp_path / 'synthetic_dyn_call.py'
    synthetic_dyn_call.write_text("async def f(m):\n    return await call(m, {})\n", encoding='utf-8')
    with pytest.raises(ValueError, match='Dynamic worker RPC'):
        extract_worker_dispatch_methods([synthetic_dyn_call])

    synthetic_unknown_attr = tmp_path / 'synthetic_attr.py'
    synthetic_unknown_attr.write_text("async def f(worker):\n    return await worker.secret_eval()\n", encoding='utf-8')
    with pytest.raises(ValueError, match='Unrecognized worker method'):
        extract_worker_dispatch_methods([synthetic_unknown_attr])

    # CLI subcommands (excluding serve) match UNEXPOSED_CLI_CAPABILITIES 1:1.
    cli_commands = extract_cli_commands()
    assert 'cli.prepare' in cli_commands
    assert 'cli.serve' not in cli_commands
    cli_drift = diff_cli_capabilities(cli_commands)
    assert cli_drift.ok, cli_drift

    # Unmodeled CLI add_parser or dynamic descriptions fail closed.
    bad_cli = tmp_path / 'bad_cli.py'
    bad_cli.write_text(
        "def main(sub, cmd):\n    descriptions = dict(prepare='x')\n    sub.add_parser(cmd)\n",
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='Unrecognized add_parser'):
        extract_cli_commands(bad_cli)


def test_every_unexposed_capability_carries_substantive_rationale():
    for group in (UNEXPOSED_ROUTES, UNEXPOSED_WORKER_METHODS, UNEXPOSED_CLI_CAPABILITIES):
        assert group
        for key, rationale in group.items():
            assert len(rationale.strip()) >= MIN_RATIONALE_LENGTH, key

    for route in (*EXPOSED_HTTP_ROUTES, *WRAPPED_ARCHIVE_SEARCH_ROUTES, *UNEXPOSED_ROUTES):
        assert re.match(r'^(GET|POST|PUT|PATCH|DELETE|OPTIONS) /', route), route


def test_openapi_route_extractor_excludes_admin_prefix_and_drift_detectors_fire():
    routes = public_routes_from_openapi({
        'paths': {
            '/v1/health': {'get': {}},
            '/v1/search': {'post': {}},
            '/v1/section': {'get': {}, 'parameters': []},
            f'{ADMIN_ROUTE_PREFIX}keys': {'get': {}, 'post': {}},
        },
    })
    assert routes == ('GET /v1/health', 'GET /v1/section', 'POST /v1/search')
    assert set(routes) == set(WRAPPED_ARCHIVE_SEARCH_ROUTES)

    with pytest.raises(ValueError, match='paths'):
        public_routes_from_openapi({})

    # Proves drift checks catch both unknown additions and dropped capabilities.
    tool_drift = diff_tool_surface([*(TOOL_NAMES - {'get_overview'}), 'rogue_tool'])
    assert not tool_drift.ok
    assert tool_drift.unknown == ('rogue_tool',)
    assert tool_drift.missing == ('get_overview',)

    route_drift = diff_http_routes(['GET /ready', 'POST /mcp', 'GET /v1/undocumented', f'POST {ADMIN_ROUTE_PREFIX}reset'])
    assert not route_drift.ok
    assert route_drift.unknown == ('GET /v1/undocumented',)
    assert 'GET /' in route_drift.missing
    assert f'POST {ADMIN_ROUTE_PREFIX}reset' not in route_drift.unknown

    worker_drift = diff_worker_methods(['overview', 'unaccounted_helper'])
    assert not worker_drift.ok
    assert worker_drift.unknown == ('unaccounted_helper',)
    assert 'warm' in worker_drift.missing

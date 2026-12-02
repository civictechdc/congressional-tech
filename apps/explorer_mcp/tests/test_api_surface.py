"""Closed-world capability surface manifest and drift tests for Congress Explorer MCP."""
import asyncio
from pathlib import Path
import re

from fastmcp import Client
import pytest

from congressional_explorer_mcp import ARCHIVE_SEARCH_TOOLS, TOOL_NAMES
from congressional_explorer_mcp.api_surface import (
    ADMIN_ROUTE_PREFIX,
    EXPOSED_HTTP_ROUTES,
    MANIFEST_ALL_TOOLS,
    MANIFEST_ARCHIVE_SEARCH_TOOLS,
    MANIFEST_LOCAL_TOOLS,
    MIN_RATIONALE_LENGTH,
    SERVER_HTTP_ROUTES,
    UNEXPOSED_CLI_CAPABILITIES,
    UNEXPOSED_ROUTES,
    UNEXPOSED_WORKER_METHODS,
    WRAPPED_ARCHIVE_SEARCH_ROUTES,
    WRAPPED_WORKER_METHODS,
    diff_cli_capabilities,
    diff_http_routes,
    diff_tool_surface,
    diff_worker_methods,
    extract_cli_commands,
    extract_fastmcp_http_routes,
    extract_worker_dispatch_methods,
    public_routes_from_openapi,
    validate_surface_manifest,
)
from congressional_explorer_mcp.server import create_server


def test_surface_manifest_is_internally_consistent():
    assert validate_surface_manifest() == ()
    assert MANIFEST_LOCAL_TOOLS == TOOL_NAMES
    assert MANIFEST_ARCHIVE_SEARCH_TOOLS == ARCHIVE_SEARCH_TOOLS
    assert len(MANIFEST_LOCAL_TOOLS) == 18
    assert len(MANIFEST_ALL_TOOLS) == 21


def test_registered_local_and_hosted_tools_match_surface_manifest(selection):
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

    for server in (local_server, hosted_server):
        routes = extract_fastmcp_http_routes(server)
        route_drift = diff_http_routes(routes, include_gateway_routes=False)
        assert route_drift.ok, route_drift
        assert set(routes) == set(SERVER_HTTP_ROUTES)


def test_worker_dispatch_and_cli_surfaces_are_closed_world(tmp_path):
    observed = extract_worker_dispatch_methods()
    assert 'overview' in observed
    assert 'warm' in observed
    assert 'transcript_inventory' in observed
    assert 'resolve_index_citation' in observed
    drift = diff_worker_methods(observed)
    assert drift.ok, drift
    assert not (set(WRAPPED_WORKER_METHODS) & set(UNEXPOSED_WORKER_METHODS))

    # Direct worker.call(...) dispatch cannot bypass AST surface extraction.
    synthetic = tmp_path / 'synthetic_server.py'
    synthetic.write_text("async def f(worker):\n    return await worker.call('rogue_rpc', {})\n", encoding='utf-8')
    assert extract_worker_dispatch_methods([synthetic]) == ('rogue_rpc',)

    # CLI subcommands (excluding serve) match UNEXPOSED_CLI_CAPABILITIES 1:1.
    cli_commands = extract_cli_commands()
    assert 'cli.prepare' in cli_commands
    assert 'cli.serve' not in cli_commands
    cli_drift = diff_cli_capabilities(cli_commands)
    assert cli_drift.ok, cli_drift


def test_every_unexposed_capability_carries_substantive_rationale():
    for group in (UNEXPOSED_ROUTES, UNEXPOSED_WORKER_METHODS, UNEXPOSED_CLI_CAPABILITIES):
        assert group
        for key, rationale in group.items():
            assert len(rationale.strip()) >= MIN_RATIONALE_LENGTH, key

    # Gateway source stays aligned with declared EXPOSED_HTTP_ROUTES.
    gateway_ts = (Path(__file__).parents[1] / 'cloudflare/src/gateway.ts').read_text(encoding='utf-8')
    assert '"/mcp"' in gateway_ts and '"/ready"' in gateway_ts and 'url.pathname === "/"' in gateway_ts
    for route in EXPOSED_HTTP_ROUTES:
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

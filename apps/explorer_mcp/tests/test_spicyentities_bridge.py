"""Tests for Congress Explorer MCP SpicyEntities bridge (`resolve_entity`)."""
import asyncio
from pathlib import Path

from fastmcp import Client
import pytest

from congressional_explorer_mcp.server import create_server
from congressional_explorer_mcp.spicyentities_bridge import (
    external_url,
    normalize_scheme,
    resolve_spicy_entity,
)

LOCAL_PACK = Path.home() / 'Work' / 'artifacts' / 'spicyentities-public-lookup-pack' / 'manifest.json'
LOCAL_CAT = Path.home() / 'Work' / 'artifacts' / 'spicyentities-cat-20261204' / 'spicyentities-cat' / 'catalog.lock.json'


def test_scheme_normalization_and_external_urls():
    assert normalize_scheme('UEI') == 'sam'
    assert normalize_scheme('sec-cik') == 'sec'
    assert normalize_scheme('witness_key') == 'ct_witness_appearance'
    assert external_url('bioguide', 'S000148') == 'https://bioguide.congress.gov/search/bio/S000148'
    assert external_url('ror', '042nb2s44') == 'https://ror.org/042nb2s44'


@pytest.mark.skipif(not (LOCAL_PACK.is_file() or LOCAL_CAT.is_file()), reason='Local SpicyEntities pack/catalog not present')
def test_resolve_entity_mcp_tool_end_to_end(selection):
    server = create_server(selection)

    async def run():
        async with Client(server) as client:
            member = await client.call_tool('resolve_entity', {'query': {'system': 'bioguide', 'identifier': 'S000148'}})
            agency = await client.call_tool('resolve_entity', {'query': {'system': 'fr_agency', 'identifier': '575'}})
            witness = await client.call_tool('resolve_entity', {'query': {'system': 'witness_key', 'identifier': '00052c97c022afb8'}})
            search = await client.call_tool('resolve_entity', {'query': {'system': 'name', 'identifier': 'Environmental Protection Agency', 'entity_kind': 'organization', 'limit': 3}})
            return member.data, agency.data, witness.data, search.data

    m_data, a_data, w_data, s_data = asyncio.run(run())
    assert m_data['status'] == 'ok' and m_data['resolved'] is True
    assert m_data['entities'][0]['entity_id'] == 'person:2d5a62b3d50d73fa'
    assert len(m_data['entities'][0]['identifiers']) >= 10
    assert m_data['entities'][0]['cross_stack_links']['spicygov']

    assert a_data['status'] == 'ok' and a_data['resolved'] is True
    assert a_data['entities'][0]['current_successor_entity_ids'] == ['org:32071ce596771c24']

    assert w_data['status'] == 'ok' and w_data['resolved'] is True
    assert w_data['witness_decisions'][0]['decision'] == 'accepted'

    assert s_data['status'] == 'ok' and s_data['resolved'] is True
    assert s_data['count'] >= 1

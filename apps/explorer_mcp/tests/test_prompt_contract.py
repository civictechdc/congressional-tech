"""Compiled PromptContract and tool_ref drift tests for Congress Explorer MCP."""
import asyncio

from fastmcp import Client
import pytest

from congressional_explorer_mcp.api_surface import MANIFEST_ALL_TOOLS, MANIFEST_LOCAL_TOOLS
from congressional_explorer_mcp.prompt_contract import (
    PROMPT_CONTRACTS,
    SERVER_INSTRUCTIONS_HOSTED_CONTRACT,
    SERVER_INSTRUCTIONS_LOCAL_CONTRACT,
    PromptArg,
    PromptContract,
    build_server_instructions,
    diff_prompt_contract,
    prompts_for_profile,
    register_prompts,
    render_prompt,
    sample_args,
    tool_ref,
)
from congressional_explorer_mcp.server import create_server


def test_all_prompt_contracts_and_server_instructions_have_zero_drift():
    all_contracts = (
        SERVER_INSTRUCTIONS_LOCAL_CONTRACT,
        SERVER_INSTRUCTIONS_HOSTED_CONTRACT,
        *PROMPT_CONTRACTS,
    )
    names = [contract.name for contract in all_contracts]
    assert len(names) == len(set(names)), 'Duplicate prompt contract names'

    for contract in all_contracts:
        registered = MANIFEST_ALL_TOOLS if contract.profile == 'archive_search' else MANIFEST_LOCAL_TOOLS
        drift = diff_prompt_contract(contract, sample_args(contract), registered=registered)
        assert drift.ok, f'{contract.name} drift: {drift}'
        assert drift.unknown_tools == ()
        assert drift.unused_tools == ()
        assert drift.undeclared_mentioned_tools == ()
        assert drift.missing_args == ()


def test_server_registers_profile_prompts_and_renders_them_over_mcp(selection):
    async def check(search_origin):
        server = create_server(selection, search_origin=search_origin)
        assert server.instructions == build_server_instructions(include_archive_search=bool(search_origin))
        expected = prompts_for_profile(include_archive_search=bool(search_origin))
        async with Client(server) as client:
            listed = await client.list_prompts()
            assert [p.name for p in listed] == [c.name for c in expected]
            listed_by_name = {p.name: p for p in listed}
            tools = {t.name for t in await client.list_tools()}
            for contract in expected:
                drift = diff_prompt_contract(contract, sample_args(contract), registered=tools)
                assert drift.ok, f'{contract.name}: {drift}'
                # Verify FastMCP publishes declared PromptArg descriptions and required flags on the wire.
                wire_args = {a.name: a for a in (listed_by_name[contract.name].arguments or ())}
                assert set(wire_args) == {a.name for a in contract.args}
                for declared in contract.args:
                    assert wire_args[declared.name].description == declared.description
                    assert bool(wire_args[declared.name].required) is declared.required
                rendered = await client.get_prompt(contract.name, sample_args(contract))
                text = rendered.messages[0].content.text
                assert text == render_prompt(contract, sample_args(contract))
                for tool_name in contract.tools:
                    assert tool_name in text

            # Verify and document FastMCP 4.1.4 wire behavior: extra unknown keys are ignored by
            # FastMCP's FunctionPrompt parameter filter, whereas blank required args fail over the wire.
            with_extra = await client.get_prompt('research_bill_dossier', {'bill_id': '119-hr-1', 'extra': 'ignored'})
            assert '119-hr-1' in with_extra.messages[0].content.text
            with pytest.raises(Exception, match='non-empty'):
                await client.get_prompt('research_bill_dossier', {'bill_id': '   '})

    asyncio.run(check(None))
    asyncio.run(check('https://search.example.test'))


def test_tool_ref_and_argument_validation_refuse_invalid_usage():
    ref = tool_ref(['get_entity'])
    assert ref('get_entity') == 'get_entity'
    with pytest.raises(ValueError, match='does not declare'):
        ref('query_sql')

    strict_ref = tool_ref(['renamed_tool'], allowed=MANIFEST_LOCAL_TOOLS)
    with pytest.raises(ValueError, match='does not register'):
        strict_ref('renamed_tool')

    bill_contract = next(c for c in PROMPT_CONTRACTS if c.name == 'research_bill_dossier')
    with pytest.raises(ValueError, match='requires argument'):
        render_prompt(bill_contract, {})
    with pytest.raises(ValueError, match='non-empty'):
        render_prompt(bill_contract, {'bill_id': '   '})
    with pytest.raises(ValueError, match='unknown argument'):
        render_prompt(bill_contract, {'bill_id': '119-hr-1', 'extra': 'bad'})

    acct_contract = next(c for c in PROMPT_CONTRACTS if c.name == 'audit_document_accountability')
    assert "churn_kind='all'" in render_prompt(acct_contract, {})
    assert "churn_kind='removed'" in render_prompt(acct_contract, {'churn_kind': 'removed'})


def test_diff_prompt_contract_catches_unknown_unused_undeclared_and_dropped_args():
    stale_unknown = PromptContract(
        name='stale_unknown',
        title='Stale unknown',
        description='Points at a renamed tool.',
        args=(PromptArg(name='bill_id', description='Bill ID'),),
        tools=('get_bill_renamed',),
        builder=lambda args, tool: f"Call {tool('get_bill_renamed')} for {args['bill_id']}.",
    )
    drift = diff_prompt_contract(stale_unknown, {'bill_id': '119-hr-1'}, registered=MANIFEST_LOCAL_TOOLS)
    assert not drift.ok
    assert drift.unknown_tools == ('get_bill_renamed',)
    assert drift.unused_tools == ()
    with pytest.raises(ValueError, match='does not register'):
        render_prompt(stale_unknown, {'bill_id': '119-hr-1'}, allowed_tools=MANIFEST_LOCAL_TOOLS)

    class _DummyMcp:
        def prompt(self, **_kwargs):
            return lambda fn: fn

    with pytest.raises(ValueError, match='not registered in this profile'):
        register_prompts(_DummyMcp(), include_archive_search=True, allowed_tools=MANIFEST_LOCAL_TOOLS)

    stale_unused = PromptContract(
        name='stale_unused',
        title='Stale unused',
        description='Declares a tool the prose no longer calls.',
        args=(PromptArg(name='bill_id', description='Bill ID'),),
        tools=('get_entity', 'get_roll_calls'),
        builder=lambda args, tool: f"Call {tool('get_entity')} for {args['bill_id']}.",
    )
    drift = diff_prompt_contract(stale_unused, {'bill_id': '119-hr-1'}, registered=MANIFEST_LOCAL_TOOLS)
    assert not drift.ok
    assert drift.unused_tools == ('get_roll_calls',)

    hardcoded_mention = PromptContract(
        name='hardcoded_mention',
        title='Hardcoded mention',
        description='Mentions query_sql in raw prose without declaring it.',
        args=(PromptArg(name='bill_id', description='Bill ID'),),
        tools=('get_entity',),
        builder=lambda args, tool: f"Call {tool('get_entity')} or query_sql for {args['bill_id']}.",
    )
    drift = diff_prompt_contract(hardcoded_mention, {'bill_id': '119-hr-1'}, registered=MANIFEST_LOCAL_TOOLS)
    assert not drift.ok
    assert drift.undeclared_mentioned_tools == ('query_sql',)

    dropped_arg = PromptContract(
        name='dropped_arg',
        title='Dropped arg',
        description='Forgets to interpolate an argument.',
        args=(PromptArg(name='bill_id', description='Bill ID'),),
        tools=('get_entity',),
        builder=lambda _args, tool: f"Call {tool('get_entity')} without the argument.",
    )
    drift = diff_prompt_contract(dropped_arg, {'bill_id': '119-hr-1'}, registered=MANIFEST_LOCAL_TOOLS)
    assert not drift.ok
    assert drift.missing_args == ('bill_id',)

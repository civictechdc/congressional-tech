"""Deterministic in-memory MCP prompt evaluation harness tests."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from congressional_explorer_mcp.prompt_eval import (
    InMemoryToolDriver,
    ObservedToolCall,
    PromptEvalError,
    RunOutcome,
    _RecordingClient,
    answer_excerpt,
    evaluate_prompts,
    labeled_token_check,
    labeled_value_check,
    main as eval_main,
    names_token,
    normalize_tool_name,
    release_id_check,
    reports_number,
    sampled_action_count_check,
    tool_check,
)
from congressional_explorer_mcp.release import prepare
from congressional_explorer_mcp.server import create_server
from conftest import CURRENT


class _FixedDriver:
    def __init__(self, handler, *, name='fixed-test-driver', billing='test', close_error: Exception | None = None):
        self._handler = handler
        self.name = name
        self.billing = billing
        self.closed = False
        self._close_error = close_error

    async def run(self, prompt_name, prompt_text, user_message, client):
        return await self._handler(prompt_name, prompt_text, user_message, client)

    async def close(self):
        self.closed = True
        if self._close_error is not None:
            raise self._close_error


def test_in_memory_prompt_eval_passes_end_to_end_against_phase2_release(selection):
    server = create_server(selection)
    report = asyncio.run(evaluate_prompts(server, InMemoryToolDriver()))
    report.assert_passed()
    assert report.failed == 0
    assert report.graded == 5
    assert report.ungraded_prompts == ()
    assert report.unselected_prompts == ()
    # Citation reopening is not yet covered by an automated case and stays explicitly disclosed.
    assert 'resolve_citation' in report.uncovered_capabilities
    by_prompt = {item.prompt: item for item in report.results}
    assert by_prompt['research_bill_dossier'].status == 'pass'
    assert 'get_entity' in by_prompt['research_bill_dossier'].observed_tools
    assert by_prompt['inspect_hearing_dossier'].status == 'pass'
    assert by_prompt['investigate_organization_testimony'].status == 'pass'
    assert by_prompt['audit_document_accountability'].status == 'pass'
    assert by_prompt['run_bill_documents_sql_recipe'].status == 'pass'
    # Verify 1-hop organization redirect was checked against ground truth.
    org_checks = {c.name: c.ok for c in by_prompt['investigate_organization_testimony'].checks}
    assert org_checks['reports redirected_from org_id'] is True
    assert org_checks['reports canonical org_id'] is True
    assert 'PASS research_bill_dossier' in report.format_summary()


def test_prompt_eval_records_observed_calls_and_rejects_fabricated_claims_or_unlabeled_numbers(selection):
    server = create_server(selection)

    async def sloppy(prompt_name, prompt_text, user_message, client):
        # Claims get_entity in tools_called WITHOUT actually invoking MCP, and puts a stray number in prose.
        return RunOutcome(
            ok=True,
            text='Bill 119-hr-1: Fabricated Bill Name. Unrelated section 220 mentions text; yea tally 999.',
            tools_called=frozenset({'mcp__congress__get_entity'}),
            iterations=1,
        )

    driver = _FixedDriver(sloppy)
    report = asyncio.run(evaluate_prompts(server, driver, case_names=['research_bill_dossier']))
    assert driver.closed is True
    assert report.graded == 1
    assert report.failed == 1
    result = report.results[0]
    assert result.status == 'fail'
    assert result.observed_tools == ()
    checks = {c.name: c.ok for c in result.checks}
    # Never trusts driver-claimed tools_called when no real MCP call was observed!
    assert checks['calls get_entity'] is False
    assert checks['calls get_bill_actions'] is False
    assert checks['calls get_roll_calls'] is False
    assert checks['reports bill title'] is False
    assert checks['reports yea tally'] is False
    assert 'driver answered:' in report.format_summary()
    with pytest.raises(PromptEvalError, match='research_bill_dossier'):
        report.assert_passed()


def test_prompt_eval_fails_when_rendered_prompt_is_corrupted_mutation(selection):
    # 1. Corrupt tool name: get_roll_calls -> get_broken_votes.
    def corrupt_tool_name(prompt_name: str, prompt_text: str) -> str:
        if prompt_name == 'research_bill_dossier':
            return prompt_text.replace('get_roll_calls', 'get_broken_votes')
        return prompt_text

    report = asyncio.run(
        evaluate_prompts(
            create_server(selection),
            InMemoryToolDriver(),
            case_names=['research_bill_dossier'],
            prompt_transform=corrupt_tool_name,
        )
    )
    assert report.failed == 1
    result = report.results[0]
    assert result.status == 'fail'
    assert 'get_roll_calls' not in result.observed_tools
    checks = {c.name: c.ok for c in result.checks}
    assert checks['calls get_roll_calls'] is False
    with pytest.raises(PromptEvalError, match='research_bill_dossier'):
        report.assert_passed()

    # 2. Corrupt required argument instruction: measure_key='...' -> measure_key='wrong-bill'.
    def corrupt_argument_instruction(prompt_name: str, prompt_text: str) -> str:
        if prompt_name == 'research_bill_dossier':
            return prompt_text.replace("measure_key='", "measure_key='wrong-")
        return prompt_text

    arg_report = asyncio.run(
        evaluate_prompts(
            create_server(selection),
            InMemoryToolDriver(),
            case_names=['research_bill_dossier'],
            prompt_transform=corrupt_argument_instruction,
        )
    )
    assert arg_report.failed == 1
    arg_checks = {c.name: c.ok for c in arg_report.results[0].checks}
    assert arg_checks['calls search_documents'] is False
    with pytest.raises(PromptEvalError, match='research_bill_dossier'):
        arg_report.assert_passed()

    # 3. F7: Corrupt ONLY the second hearing tool's event_id instruction (get_transcript) independently of get_hearing_bundle.
    def corrupt_second_hearing_event_id(prompt_name: str, prompt_text: str) -> str:
        if prompt_name == 'inspect_hearing_dossier':
            return re.sub(r'(get_transcript\b[^.\n]*?event_id=)\d+', r'\g<1>999999', prompt_text)
        return prompt_text

    hearing_report = asyncio.run(
        evaluate_prompts(
            create_server(selection),
            InMemoryToolDriver(),
            case_names=['inspect_hearing_dossier'],
            prompt_transform=corrupt_second_hearing_event_id,
        )
    )
    assert hearing_report.failed == 1
    hearing_checks = {c.name: c.ok for c in hearing_report.results[0].checks}
    assert hearing_checks['calls get_hearing_bundle'] is True
    assert hearing_checks['calls get_transcript'] is False

    # 3b. F4 (r4): Deleting the second hearing tool's event_id entirely (without borrowing the first prompt ID) MUST fail!
    def delete_second_hearing_event_id(prompt_name: str, prompt_text: str) -> str:
        if prompt_name == 'inspect_hearing_dossier':
            return re.sub(r'(get_transcript\b[^.\n]*?)for event_id=\d+', r'\1', prompt_text)
        return prompt_text

    deleted_hearing_report = asyncio.run(
        evaluate_prompts(
            create_server(selection),
            InMemoryToolDriver(),
            case_names=['inspect_hearing_dossier'],
            prompt_transform=delete_second_hearing_event_id,
        )
    )
    assert deleted_hearing_report.failed == 1
    deleted_hearing_checks = {c.name: c.ok for c in deleted_hearing_report.results[0].checks}
    assert deleted_hearing_checks['calls get_hearing_bundle'] is True
    assert deleted_hearing_checks['calls get_transcript'] is False

    # 4. F8/F9: Post-call mutation of nested query dict on SUCCESSFUL calls cannot alter recorded wire arguments
    # (both directions: mutating a valid call to a wrong ID still passes; mutating a wrong successful search to real ID still fails).
    async def post_call_mutating_driver(prompt_name, prompt_text, user_message, client):
        id_match = re.search(r"id='([^']+)'", prompt_text)
        real_bill_id = id_match.group(1) if id_match else '119-hr-1'
        # Valid successful get_entity call, then mutated post-call to a bogus ID -> MUST STILL RECEIVE CREDIT!
        valid_query = {'table': 'bills', 'id': real_bill_id}
        res_ok = await client.call_tool('get_entity', {'query': valid_query}, raise_on_error=False)
        assert getattr(res_ok, 'is_error', False) is False
        valid_query['id'] = 'mutated-bogus-id'
        # Wrong-argument successful search_documents call (returns 0 rows, is_error=False), then mutated post-call -> MUST FAIL!
        wrong_search_query = {'measure_key': 'wrong-bill-id', 'limit': 5}
        res_search = await client.call_tool('search_documents', {'query': wrong_search_query}, raise_on_error=False)
        assert getattr(res_search, 'is_error', False) is False
        wrong_search_query['measure_key'] = real_bill_id
        return RunOutcome(ok=True, text=f'Bill {real_bill_id}.', iterations=1)

    mutation_report = asyncio.run(
        evaluate_prompts(
            create_server(selection),
            _FixedDriver(post_call_mutating_driver),
            case_names=['research_bill_dossier'],
        )
    )
    mutation_checks = {c.name: c.ok for c in mutation_report.results[0].checks}
    assert mutation_checks['calls get_entity'] is True
    assert mutation_checks['calls search_documents'] is False

    # 5. F8: Low-level call_tool_mcp returning is_error=True with OTHERWISE-MATCHING valid arguments MUST fail tool_check.
    class _ErroringLowLevelClient:
        async def call_tool_mcp(self, name, arguments=None, **kwargs):
            return SimpleNamespace(is_error=True, content=[])

    async def check_low_level_error_recording():
        recorder = _RecordingClient(_ErroringLowLevelClient())
        valid_args = {'query': {'table': 'bills', 'id': '119-hr-1'}}
        await recorder.call_tool_mcp('get_entity', valid_args)
        # Also mutate nested dict post-call to verify deep-copy on call_tool_mcp too.
        valid_args['query']['id'] = 'mutated-after-call'
        assert len(recorder.calls) == 1
        assert recorder.calls[0].is_error is True
        assert recorder.calls[0].arguments == {'query': {'table': 'bills', 'id': '119-hr-1'}}
        assert tool_check(recorder.calls, 'get_entity', required_args={'table': 'bills', 'id': '119-hr-1'}).ok is False

    asyncio.run(check_low_level_error_recording())

    # End-to-end call_tool_mcp interception check against the real FastMCP server.
    async def error_and_low_level_driver(prompt_name, prompt_text, user_message, client):
        await client.call_tool_mcp('get_dataset_status', {})
        await client.call_tool_mcp('get_entity', {'query': {'table': 'nonexistent_table', 'id': 'x'}})
        return RunOutcome(ok=True, text='Bill 119-hr-1.', iterations=1)

    low_level_report = asyncio.run(
        evaluate_prompts(create_server(selection), _FixedDriver(error_and_low_level_driver), case_names=['research_bill_dossier'])
    )
    assert 'get_dataset_status' in low_level_report.results[0].observed_tools
    low_checks = {c.name: c.ok for c in low_level_report.results[0].checks}
    assert low_checks['calls get_entity'] is False


def test_prompt_eval_fails_on_driver_outage_and_refuses_zero_graded_fixture_skips(selection, tmp_path):
    server = create_server(selection)

    async def unavailable(prompt_name, prompt_text, user_message, client):
        return RunOutcome(ok=False, reason='driver unavailable', input_tokens=10, cost_usd=0.01)

    driver = _FixedDriver(unavailable)
    report = asyncio.run(evaluate_prompts(server, driver))
    assert driver.closed is True
    assert report.failed == len(report.results)
    assert report.skipped == 0
    assert report.total_input_tokens == 10 * len(report.results)
    with pytest.raises(PromptEvalError, match='prompt eval failed'):
        report.assert_passed()

    # Legacy release without organizations table skips organization case -> 0 graded -> refused
    # AND skipped prompt stays explicitly in ungraded_prompts (not disguised as graded coverage).
    legacy_selection = prepare(tmp_path / 'legacy', CURRENT / 'manifest.json')
    legacy_server = create_server(legacy_selection)
    legacy_report = asyncio.run(
        evaluate_prompts(legacy_server, InMemoryToolDriver(), case_names=['investigate_organization_testimony'])
    )
    assert legacy_report.graded == 0
    assert legacy_report.results[0].status == 'skipped'
    assert 'investigate_organization_testimony' in legacy_report.ungraded_prompts
    assert 'investigate_organization_testimony' not in legacy_report.unselected_prompts
    assert 'no organizations table' in legacy_report.results[0].reason
    assert 'A skip is not a pass.' in legacy_report.format_summary()
    with pytest.raises(PromptEvalError, match='graded nothing'):
        legacy_report.assert_passed()


def test_prompt_eval_cleanup_on_unknown_case_and_close_error_preservation(selection):
    real_driver = InMemoryToolDriver()

    # Unknown case validation error still closes the supplied driver cleanly.
    bad_case_driver = _FixedDriver(real_driver.run)
    with pytest.raises(ValueError, match='Unknown prompt eval case'):
        asyncio.run(evaluate_prompts(create_server(selection), bad_case_driver, case_names=['nonexistent_case']))
    assert bad_case_driver.closed is True

    # Driver close() exception preserves completed CaseResult verdicts on the returned report
    # while still causing assert_passed() to fail loudly (including empty-message exceptions!).
    failing_close_driver = _FixedDriver(real_driver.run, close_error=RuntimeError('cleanup socket stuck'))
    report = asyncio.run(
        evaluate_prompts(create_server(selection), failing_close_driver, case_names=['research_bill_dossier'])
    )
    assert failing_close_driver.closed is True
    assert report.passed == 1
    assert report.cleanup_error == 'RuntimeError: cleanup socket stuck'
    assert 'Driver cleanup error: RuntimeError: cleanup socket stuck' in report.format_summary()
    with pytest.raises(PromptEvalError, match='cleanup failed'):
        report.assert_passed()

    empty_msg_close_driver = _FixedDriver(real_driver.run, close_error=RuntimeError())
    empty_report = asyncio.run(
        evaluate_prompts(create_server(selection), empty_msg_close_driver, case_names=['research_bill_dossier'])
    )
    assert empty_msg_close_driver.closed is True
    assert empty_report.passed == 1
    assert empty_report.cleanup_error == 'RuntimeError'
    assert 'Driver cleanup error: RuntimeError' in empty_report.format_summary()
    with pytest.raises(PromptEvalError, match='cleanup failed'):
        empty_report.assert_passed()

    # Hosted profile explicitly discloses search_archived_passages in ungraded & uncovered capabilities.
    hosted_report = asyncio.run(
        evaluate_prompts(create_server(selection), InMemoryToolDriver(), case_names=['research_bill_dossier'], include_archive_search=True)
    )
    assert 'search_archived_passages' in hosted_report.unselected_prompts
    assert 'search_archived_passages' in hosted_report.ungraded_prompts
    assert 'search_archived_passages' in hosted_report.uncovered_capabilities


def test_prompt_eval_isolates_single_case_exception_as_failure_without_losing_other_verdicts(selection):
    server = create_server(selection)
    real_driver = InMemoryToolDriver()

    async def flaky(prompt_name, prompt_text, user_message, client):
        if prompt_name == 'inspect_hearing_dossier':
            raise RuntimeError('simulated transport glitch')
        return await real_driver.run(prompt_name, prompt_text, user_message, client)

    report = asyncio.run(
        evaluate_prompts(
            server,
            _FixedDriver(flaky),
            case_names=['research_bill_dossier', 'inspect_hearing_dossier'],
        )
    )
    by_prompt = {item.prompt: item for item in report.results}
    assert by_prompt['research_bill_dossier'].status == 'pass'
    assert by_prompt['inspect_hearing_dossier'].status == 'fail'
    assert 'simulated transport glitch' in by_prompt['inspect_hearing_dossier'].reason
    assert report.passed == 1
    assert report.failed == 1
    with pytest.raises(PromptEvalError, match='inspect_hearing_dossier'):
        report.assert_passed()


def test_prompt_eval_cli_and_deterministic_graders(tmp_path, phase2, capsys):
    assert normalize_tool_name('mcp__congress_explorer__get_entity') == 'get_entity'
    assert normalize_tool_name('get_entity') == 'get_entity'
    observed = [ObservedToolCall(name='mcp__congress__get_entity', arguments={'query': {'table': 'bills', 'id': '119-hr-1'}})]
    assert tool_check(observed, 'get_entity', required_args={'table': 'bills', 'id': '119-hr-1'}).ok is True
    assert tool_check(observed, 'get_entity', required_args={'table': 'bills', 'id': '119-hr-999'}).ok is False

    assert reports_number('House passed 220 to 210.', 220) is True
    assert reports_number('Total: 12,345 rows.', 12345) is True
    assert reports_number('Actions: 42.', 42) is True
    assert reports_number('Delta: -5.', -5) is True
    assert reports_number('Delta: -5.', 5) is False
    assert reports_number('Version 42.5 released.', 42) is False
    assert reports_number('Bill 119-hr-1 passed.', 1) is False
    assert reports_number('Code 1220 or 0.220 only.', 220) is False

    # Labeled value check refuses stray numbers, signed-value sign loss ("yea -220"), forward/reversed tally confusion!
    assert labeled_value_check('Section 220 has text. Roll call yea 999.', r'\byea\b', 220, label='yea').ok is False
    assert labeled_value_check('Roll call yea -220.', r'\byea(?:s)?\b', 220, label='yea').ok is False
    assert labeled_value_check('Roll call yea -220.', r'\byea(?:s)?\b', -220, label='yea').ok is True
    assert labeled_value_check('Roll call yea 999 nay 220.', r'\byea(?:s)?\b', 220, label='yea').ok is False
    assert labeled_value_check('Roll call nay 220 yea 999.', r'\byea(?:s)?\b', 220, label='yea').ok is False
    assert labeled_value_check('Roll call nay 220 yea.', r'\byea(?:s)?\b', 220, label='yea').ok is False
    assert labeled_value_check('Roll call yea 220 nay 210.', r'\byea(?:s)?\b', 220, label='yea').ok is True
    assert labeled_value_check('Roll call: 220 yea, 210 nay.', r'\byea(?:s)?\b', 220, label='yea').ok is True
    # Sampling qualifier must modify the action-count phrase itself (not another sentence OR a trailing comma-conjunction clause).
    assert sampled_action_count_check('We sampled one document. Actions recorded: 3.', 3).ok is False
    assert sampled_action_count_check('Actions recorded: 3, and we sampled one document.', 3).ok is False
    assert sampled_action_count_check('Actions sampled (first page, limit 50): 3.', 3).ok is True
    assert sampled_action_count_check('Actions recorded: 3 (first page, limit 50).', 3).ok is True
    assert labeled_token_check('Other text org-old; redirected_from org-other.', r'\bredirected_from\b', 'org-old', label='redir').ok is False
    assert labeled_token_check('Canonical org-new, redirected_from org-old.', r'\bredirected_from\b', 'org-old', label='redir').ok is True
    errored_call = [ObservedToolCall(name='get_entity', arguments={'query': {'table': 'bills', 'id': '119-hr-1'}}, is_error=True)]
    assert tool_check(errored_call, 'get_entity', required_args={'table': 'bills', 'id': '119-hr-1'}).ok is False

    assert names_token('The Transit Funding Act passed.', 'Transit Funding Act') is True
    assert names_token('Bill 119-hr-10 is different.', '119-hr-1') is False
    assert names_token('Bill 119-hr-1-amdt is different.', '119-hr-1') is False
    full_rel = 'a1b2c3d4e5f6' + '0' * 52
    assert release_id_check(f'Release {full_rel}', full_rel).ok is True
    assert release_id_check('Release a1b2c3d4e5f6', full_rel).ok is True
    assert release_id_check(f'Unlabeled {full_rel}', full_rel).ok is False
    assert release_id_check('Release a1b2c3d4e5f6' + 'f' * 52, full_rel).ok is False
    assert answer_excerpt('x' * 50, limit=10).startswith('xxxxxxxxxx… (40 more')

    data_dir = tmp_path / 'prepared'
    prepare(data_dir, phase2)
    exit_code = eval_main(['--data-dir', str(data_dir), '--case', 'research_bill_dossier', '--json'])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"passed": 1' in out
    assert '"research_bill_dossier"' in out

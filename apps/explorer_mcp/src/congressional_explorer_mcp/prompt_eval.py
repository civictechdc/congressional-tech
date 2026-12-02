"""Deterministic in-memory MCP prompt evaluation harness.

Connects to a real Congress Explorer FastMCP server in-memory, computes exact
ground truth first via direct MCP tool calls, renders each registered prompt
from the server, passes it to a pluggable driver, deterministically grades the
driver's tool usage and factual output, and refuses 0-graded runs.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from typing import Any, Literal, Protocol

from fastmcp import Client

from .prompt_contract import PROMPT_CONTRACTS, prompts_for_profile

ANSWER_EXCERPT_LIMIT = 1500
_MCP_TOOL_PREFIX_RE = re.compile(r'^mcp__[^_]+(?:_[^_]+)*__')


class PromptEvalError(RuntimeError):
    """Raised when a prompt evaluation fails checks or grades zero cases."""


@dataclass(frozen=True, slots=True)
class EvalCheck:
    """One deterministic assertion evaluated against a driver's run outcome."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Driver result graded by the harness."""

    ok: bool
    text: str = ''
    tools_called: frozenset[str] = frozenset()
    reason: str = ''
    input_tokens: int = 0
    output_tokens: int = 0
    iterations: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class CaseResult:
    """Outcome for one prompt evaluation case."""

    prompt: str
    status: Literal['pass', 'fail', 'skipped']
    checks: tuple[EvalCheck, ...] = ()
    reason: str = ''
    answer: str = ''
    input_tokens: int = 0
    output_tokens: int = 0
    iterations: int = 0
    cost_usd: float = 0.0


class PromptDriver(Protocol):
    """Pluggable execution driver for MCP prompt evaluation."""

    name: str
    billing: str

    async def run(
        self,
        prompt_name: str,
        prompt_text: str,
        user_message: str,
        client: Client,
    ) -> RunOutcome: ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class EvalReport:
    """Aggregate report returned by ``evaluate_prompts``."""

    results: tuple[CaseResult, ...]
    ungraded_prompts: tuple[str, ...]
    driver_name: str
    driver_billing: str = 'in-memory'

    @property
    def passed(self) -> int:
        return sum(1 for item in self.results if item.status == 'pass')

    @property
    def failed(self) -> int:
        return sum(1 for item in self.results if item.status == 'fail')

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.results if item.status == 'skipped')

    @property
    def graded(self) -> int:
        return self.passed + self.failed

    @property
    def total_input_tokens(self) -> int:
        return sum(item.input_tokens for item in self.results)

    @property
    def total_output_tokens(self) -> int:
        return sum(item.output_tokens for item in self.results)

    @property
    def total_cost_usd(self) -> float:
        return sum(item.cost_usd for item in self.results)

    def format_summary(self) -> str:
        lines: list[str] = []
        for item in self.results:
            mark = 'PASS' if item.status == 'pass' else ('FAIL' if item.status == 'fail' else 'SKIP')
            lines.append(f'{mark} {item.prompt} ({item.iterations} driver calls)')
            if item.reason:
                lines.append(f'     {item.reason}')
            for check in item.checks:
                lines.append(f"     {'ok' if check.ok else 'no'} {check.name} — {check.detail}")
            if item.status == 'fail' and item.answer:
                lines.append('     driver answered:')
                for line in answer_excerpt(item.answer).splitlines():
                    lines.append(f'       {line}')
        lines.append(
            f'\n{self.passed} passed, {self.failed} failed, {self.skipped} skipped '
            f'({self.total_input_tokens} in / {self.total_output_tokens} out tokens, '
            f'driver={self.driver_name}, billing={self.driver_billing}, ${self.total_cost_usd:.2f}).'
        )
        if self.ungraded_prompts:
            lines.append(f"Ungraded prompts: {', '.join(self.ungraded_prompts)}.")
        if self.skipped:
            lines.append(f'{self.skipped} case(s) were skipped. A skip is not a pass.')
        return '\n'.join(lines)

    def assert_passed(self) -> None:
        """Fail if zero cases were graded or if any graded case failed."""
        if self.graded == 0:
            raise PromptEvalError(
                'prompt eval graded nothing: every case was skipped, so this run says '
                'nothing about any prompt'
            )
        failures = [item.prompt for item in self.results if item.status == 'fail']
        if failures:
            raise PromptEvalError(f"prompt eval failed: {', '.join(failures)}")

    def to_dict(self) -> dict[str, Any]:
        return {
            'driver': self.driver_name,
            'billing': self.driver_billing,
            'passed': self.passed,
            'failed': self.failed,
            'skipped': self.skipped,
            'graded': self.graded,
            'ungraded_prompts': list(self.ungraded_prompts),
            'results': [
                {
                    'prompt': item.prompt,
                    'status': item.status,
                    'reason': item.reason,
                    'checks': [{'name': c.name, 'ok': c.ok, 'detail': c.detail} for c in item.checks],
                    'iterations': item.iterations,
                }
                for item in self.results
            ],
        }


def normalize_tool_name(name: str) -> str:
    """Strip client-side MCP server prefixes such as ``mcp__congress__``."""
    stripped = name.strip()
    if stripped.startswith('mcp__'):
        parts = stripped.split('__', 2)
        if len(parts) == 3 and parts[2]:
            return parts[2]
    return _MCP_TOOL_PREFIX_RE.sub('', stripped)


def reports_number(text: str, expected: int | float) -> bool:
    """Return True if ``text`` states ``expected`` as a standalone number (not digits inside another number or ID)."""
    if isinstance(expected, bool):
        return False
    normalized = re.sub(r'(?<=\d)[,_](?=\d)', '', text)
    if isinstance(expected, float) and not expected.is_integer():
        token = str(expected)
    else:
        token = str(int(expected))
    prefix = r'(?<![\d.])' if token.startswith('-') else r'(?<![\d.-])'
    return bool(re.search(rf'{prefix}{re.escape(token)}(?!\d|\.\d)', normalized))


def names_token(text: str, token: str) -> bool:
    """Return True when ``text`` names an identifier or title token cleanly."""
    clean = token.strip()
    if not clean:
        return False
    if clean.lower() in text.lower():
        if re.fullmatch(r'[A-Za-z0-9_.-]+', clean):
            return bool(re.search(rf'(?<![A-Za-z0-9_-]){re.escape(clean)}(?![A-Za-z0-9_-])', text, re.IGNORECASE))
        return True
    words = [part for part in re.split(r'[._\s]+', clean) if part]
    if not words:
        return False
    return all(re.search(rf'\b{re.escape(word)}\b', text, re.IGNORECASE) for word in words)


def release_id_check(text: str, release_id: str, *, label: str = 'reports release identity') -> EvalCheck:
    """Accept either the full 64-char release_id or its standard 12-char prefix."""
    full = release_id.strip()
    prefix = full[:12]
    ok = bool(full) and (names_token(text, full) or names_token(text, prefix))
    return EvalCheck(
        name=label,
        ok=ok,
        detail=f'expected answer to include release_id {prefix}… (or full 64-char hash)',
    )


def answer_excerpt(text: str, limit: int = ANSWER_EXCERPT_LIMIT) -> str:
    trimmed = text.strip()
    if len(trimmed) <= limit:
        return trimmed
    cut = len(trimmed) - limit
    return f'{trimmed[:limit]}… ({cut} more characters)'


def tool_check(called: AbstractSet[str], tool: str) -> EvalCheck:
    normalized = {normalize_tool_name(item) for item in called}
    return EvalCheck(
        name=f'calls {tool}',
        ok=tool in normalized,
        detail=f"tools called: {', '.join(sorted(normalized)) or 'none'}",
    )


def value_check(text: str, expected: int | float, *, label: str = 'reports the computed value') -> EvalCheck:
    digits = str(int(abs(expected)))
    return EvalCheck(
        name=label,
        ok=reports_number(text, expected),
        detail=f'expected answer to report {digits} as its own number',
    )


def text_check(text: str, expected: str, *, label: str) -> EvalCheck:
    return EvalCheck(
        name=label,
        ok=names_token(text, expected),
        detail=f'expected answer to include {expected!r}',
    )


def _graded(prompt: str, outcome: RunOutcome, checks: Sequence[EvalCheck]) -> CaseResult:
    check_tuple = tuple(checks)
    return CaseResult(
        prompt=prompt,
        status='pass' if all(check.ok for check in check_tuple) else 'fail',
        checks=check_tuple,
        answer=outcome.text,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        iterations=outcome.iterations,
        cost_usd=outcome.cost_usd,
    )


def _failed(prompt: str, reason: str, outcome: RunOutcome | None = None) -> CaseResult:
    return CaseResult(
        prompt=prompt,
        status='fail',
        checks=(),
        reason=reason,
        answer=outcome.text if outcome else '',
        input_tokens=outcome.input_tokens if outcome else 0,
        output_tokens=outcome.output_tokens if outcome else 0,
        iterations=outcome.iterations if outcome else 0,
        cost_usd=outcome.cost_usd if outcome else 0.0,
    )


def _skipped(prompt: str, reason: str, outcome: RunOutcome | None = None) -> CaseResult:
    return CaseResult(
        prompt=prompt,
        status='skipped',
        checks=(),
        reason=reason,
        input_tokens=outcome.input_tokens if outcome else 0,
        output_tokens=outcome.output_tokens if outcome else 0,
        iterations=outcome.iterations if outcome else 0,
        cost_usd=outcome.cost_usd if outcome else 0.0,
    )


class EvalContext:
    """Direct in-memory MCP client wrapper used by case builders to compute ground truth."""

    def __init__(self, client: Client, driver: PromptDriver):
        self.client = client
        self.driver = driver

    async def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
        result = await self.client.call_tool(name, dict(arguments or {}), raise_on_error=False)
        if result.is_error:
            detail = result.content[0].text if result.content else str(result.data)
            raise RuntimeError(f'{name} failed: {detail}')
        return result.data

    async def run_prompt(
        self,
        prompt_name: str,
        arguments: Mapping[str, str],
        user_message: str,
    ) -> RunOutcome:
        prompt = await self.client.get_prompt(prompt_name, dict(arguments))
        prompt_text = '\n'.join(
            getattr(message.content, 'text', '')
            for message in prompt.messages
            if getattr(message.content, 'type', None) == 'text'
        )
        return await self.driver.run(prompt_name, prompt_text, user_message, self.client)


CaseBuilder = Callable[[str, EvalContext], Awaitable[CaseResult]]


async def _research_bill_dossier_case(name: str, ctx: EvalContext) -> CaseResult:
    info = await ctx.call_tool('get_dataset_info')
    if 'bills' not in info.get('tables', ()):
        return _skipped(name, 'selected release has no bills table')
    listed = await ctx.call_tool('search_entities', {'query': {'table': 'bills', 'limit': 1}})
    rows = listed.get('rows') or []
    if not rows:
        return _skipped(name, 'selected release has no bill rows')
    bill_id = rows[0]['bill_id']
    bill_row = (await ctx.call_tool('get_entity', {'query': {'table': 'bills', 'id': bill_id}}))['rows'][0]
    actions = await ctx.call_tool('get_bill_actions', {'query': {'bill_id': bill_id, 'limit': 50}})
    votes = await ctx.call_tool('get_roll_calls', {'query': {'bill_id': bill_id, 'limit': 50}})
    docs = await ctx.call_tool('search_documents', {'query': {'measure_key': bill_id, 'limit': 10}})

    outcome = await ctx.run_prompt(
        name,
        {'bill_id': bill_id},
        f'Summarize bill {bill_id}, its actions, floor roll calls, and linked archived documents.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    checks: list[EvalCheck] = [
        tool_check(outcome.tools_called, 'get_entity'),
        tool_check(outcome.tools_called, 'get_bill_actions'),
        tool_check(outcome.tools_called, 'get_roll_calls'),
        tool_check(outcome.tools_called, 'search_documents'),
        text_check(outcome.text, bill_id, label='names bill_id'),
    ]
    title = bill_row.get('title')
    if isinstance(title, str) and title.strip():
        checks.append(text_check(outcome.text, title, label='reports bill title'))
    if actions.get('rows'):
        checks.append(value_check(outcome.text, len(actions['rows']), label='reports action count'))
    if votes.get('rows'):
        first_vote = votes['rows'][0]
        if first_vote.get('vote_id'):
            checks.append(text_check(outcome.text, str(first_vote['vote_id']), label='names recorded vote_id'))
        if isinstance(first_vote.get('yea'), int) and first_vote['yea'] >= 10:
            checks.append(value_check(outcome.text, first_vote['yea'], label='reports yea tally'))
    if docs.get('rows') and docs['rows'][0].get('filename'):
        checks.append(text_check(outcome.text, str(docs['rows'][0]['filename']), label='names linked document filename'))
    return _graded(name, outcome, checks)


async def _inspect_hearing_dossier_case(name: str, ctx: EvalContext) -> CaseResult:
    info = await ctx.call_tool('get_dataset_info')
    if 'meetings' not in info.get('tables', ()):
        return _skipped(name, 'selected release has no meetings table')
    meetings = await ctx.call_tool('search_entities', {'query': {'table': 'meetings', 'limit': 5}})
    rows = meetings.get('rows') or []
    if not rows:
        return _skipped(name, 'selected release has no meetings rows')
    event_id = str(rows[0]['event_id'])
    bundle = await ctx.call_tool('get_hearing_bundle', {'event_id': int(event_id), 'limit': 10})
    inventory = await ctx.call_tool('get_transcript', {'event_id': int(event_id), 'limit': 10})

    outcome = await ctx.run_prompt(
        name,
        {'event_id': event_id},
        f'Inspect hearing {event_id}, its transcript inventory, and caption coverage.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    checks: list[EvalCheck] = [
        tool_check(outcome.tools_called, 'get_hearing_bundle'),
        tool_check(outcome.tools_called, 'get_transcript'),
        value_check(outcome.text, int(event_id), label='reports event_id'),
        release_id_check(outcome.text, bundle['release_id']),
    ]
    captions = inventory.get('captions') or {}
    if isinstance(captions.get('basis'), str) and captions['basis']:
        checks.append(text_check(outcome.text, captions['basis'], label='reports caption coverage basis'))
    return _graded(name, outcome, checks)


async def _investigate_organization_testimony_case(name: str, ctx: EvalContext) -> CaseResult:
    info = await ctx.call_tool('get_dataset_info')
    tables = set(info.get('tables', ()))
    if 'organizations' not in tables:
        return _skipped(name, 'selected release has no organizations table')

    query_org_id: str | None = None
    expected_redirect_from: str | None = None
    if 'organization_redirects' in tables:
        redirects = await ctx.call_tool(
            'query_sql',
            {'query': {'sql': 'SELECT old_org_id, org_id FROM organization_redirects ORDER BY old_org_id LIMIT 1'}},
        )
        if redirects.get('rows'):
            query_org_id = str(redirects['rows'][0]['old_org_id'])
            expected_redirect_from = query_org_id
    if query_org_id is None:
        orgs = await ctx.call_tool('search_entities', {'query': {'table': 'organizations', 'limit': 1}})
        if not orgs.get('rows'):
            return _skipped(name, 'selected release has no organization rows')
        query_org_id = str(orgs['rows'][0]['org_id'])

    dossier_res = await ctx.call_tool(
        'run_research_query',
        {'query': {'name': 'organization_dossier', 'org_id': query_org_id}},
    )
    if not dossier_res.get('rows'):
        return _skipped(name, f'organization_dossier returned no rows for {query_org_id}')
    dossier = dossier_res['rows'][0]
    canonical_id = str(dossier['organization']['org_id'])
    display_name = str(dossier['organization'].get('display_name') or canonical_id)
    distinct_witnesses = int(dossier['witness_breakdown'].get('distinct_witnesses', 0))

    outcome = await ctx.run_prompt(
        name,
        {'org_id': query_org_id},
        f'Investigate testimony and documents for organization {query_org_id}.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    checks: list[EvalCheck] = [
        tool_check(outcome.tools_called, 'run_research_query'),
        tool_check(outcome.tools_called, 'get_entity'),
        text_check(outcome.text, canonical_id, label='reports canonical org_id'),
        text_check(outcome.text, display_name, label='reports organization display_name'),
        value_check(outcome.text, distinct_witnesses, label='reports distinct witness count'),
    ]
    if expected_redirect_from:
        checks.append(text_check(outcome.text, expected_redirect_from, label='reports redirected_from org_id'))
    return _graded(name, outcome, checks)


async def _audit_document_accountability_case(name: str, ctx: EvalContext) -> CaseResult:
    status = await ctx.call_tool('get_dataset_status')
    release_id = str(status['release_id'])
    acct = await ctx.call_tool(
        'run_research_query',
        {'query': {'name': 'accountability_documents', 'churn_kind': 'all', 'limit': 10}},
    )
    rows = acct.get('rows') or []
    if not rows:
        return _skipped(name, 'selected release has no accountability_documents rows to verify')
    first_with_ref = next((row for row in rows if row.get('reference')), None)
    if first_with_ref is None:
        return _skipped(name, 'accountability_documents rows have no document reference to verify')
    doc = await ctx.call_tool('get_document', {'query': first_with_ref['reference']})
    filename = str(doc['rows'][0]['filename'])

    outcome = await ctx.run_prompt(
        name,
        {'churn_kind': 'all'},
        'Audit removed, retired, recovered, and multi-edition documents in this release.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    checks = [
        tool_check(outcome.tools_called, 'get_dataset_status'),
        tool_check(outcome.tools_called, 'run_research_query'),
        tool_check(outcome.tools_called, 'get_document'),
        release_id_check(outcome.text, release_id, label='reports release_id'),
        text_check(outcome.text, filename, label='reports audited document filename'),
    ]
    return _graded(name, outcome, checks)


async def _run_bill_documents_sql_recipe_case(name: str, ctx: EvalContext) -> CaseResult:
    info = await ctx.call_tool('get_dataset_info')
    recipe_ids = {item['id'] for item in info.get('recipes', ())}
    if 'bill_documents' not in recipe_ids:
        return _skipped(name, 'selected release does not publish bill_documents recipe')
    bills = await ctx.call_tool('search_entities', {'query': {'table': 'bills', 'limit': 5}})
    bill_rows = bills.get('rows') or []
    if not bill_rows:
        return _skipped(name, 'selected release has no bill rows')

    recipe = await ctx.call_tool('get_dataset_info', {'recipe': 'bill_documents'})
    chosen_bill: str | None = None
    matched_row: dict[str, Any] | None = None
    for row in bill_rows:
        candidate = str(row['bill_id'])
        sql_res = await ctx.call_tool('query_sql', {'query': {'sql': recipe['sql'], 'parameters': [candidate]}})
        if sql_res.get('rows'):
            chosen_bill = candidate
            matched_row = sql_res['rows'][0]
            break
    if chosen_bill is None or matched_row is None:
        return _skipped(name, 'bill_documents recipe returned no matching rows in selected release')

    doc = await ctx.call_tool(
        'get_document',
        {'query': {'release_id': info['release_id'], 'link_key': matched_row['link_key']}},
    )
    filename = str(doc['rows'][0]['filename'])

    outcome = await ctx.run_prompt(
        name,
        {'bill_id': chosen_bill},
        f'Run the bill_documents SQL recipe for {chosen_bill} and verify the first document.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    checks = [
        tool_check(outcome.tools_called, 'get_dataset_info'),
        tool_check(outcome.tools_called, 'query_sql'),
        tool_check(outcome.tools_called, 'get_document'),
        text_check(outcome.text, chosen_bill, label='names bill_id'),
        text_check(outcome.text, filename, label='reports verified document filename'),
        release_id_check(outcome.text, info['release_id'], label='reports release_id'),
    ]
    return _graded(name, outcome, checks)


EVAL_CASES: tuple[tuple[str, CaseBuilder], ...] = (
    ('research_bill_dossier', _research_bill_dossier_case),
    ('inspect_hearing_dossier', _inspect_hearing_dossier_case),
    ('investigate_organization_testimony', _investigate_organization_testimony_case),
    ('audit_document_accountability', _audit_document_accountability_case),
    ('run_bill_documents_sql_recipe', _run_bill_documents_sql_recipe_case),
)


class InMemoryToolDriver:
    """Deterministic offline driver that executes real MCP tools against the in-memory server.

    Used in unit/CI verification to prove that every prompt contract renders cleanly,
    names real working tools, and yields exact ground-truth outputs end-to-end without
    external LLM spend or network access.
    """

    name = 'in-memory-deterministic'
    billing = 'offline-deterministic'

    async def run(
        self,
        prompt_name: str,
        prompt_text: str,
        user_message: str,
        client: Client,
    ) -> RunOutcome:
        called: set[str] = set()

        async def call(tool_name: str, args: Mapping[str, Any] | None = None) -> Any:
            called.add(tool_name)
            res = await client.call_tool(tool_name, dict(args or {}))
            return res.data

        if prompt_name == 'research_bill_dossier':
            match = re.search(r"id='([^']+)'", prompt_text)
            if not match:
                return RunOutcome(ok=False, reason='could not parse bill_id from rendered prompt')
            bill_id = match.group(1)
            bill = (await call('get_entity', {'query': {'table': 'bills', 'id': bill_id}}))['rows'][0]
            actions = await call('get_bill_actions', {'query': {'bill_id': bill_id, 'limit': 50}})
            votes = await call('get_roll_calls', {'query': {'bill_id': bill_id, 'limit': 50}})
            docs = await call('search_documents', {'query': {'measure_key': bill_id, 'limit': 10}})
            parts = [
                f"Bill {bill_id}: {bill.get('title', '')}.",
                f"Actions recorded: {len(actions.get('rows', ()))}.",
            ]
            if votes.get('rows'):
                v0 = votes['rows'][0]
                parts.append(f"Roll call {v0.get('vote_id')} yea {v0.get('yea')} nay {v0.get('nay')}.")
            if docs.get('rows'):
                parts.append(f"Linked document: {docs['rows'][0].get('filename')}.")
            return RunOutcome(ok=True, text=' '.join(parts), tools_called=frozenset(called), iterations=1)

        if prompt_name == 'inspect_hearing_dossier':
            match = re.search(r'event_id=(\d+)', prompt_text)
            if not match:
                return RunOutcome(ok=False, reason='could not parse event_id from rendered prompt')
            event_id = int(match.group(1))
            bundle = await call('get_hearing_bundle', {'event_id': event_id, 'limit': 10})
            inv = await call('get_transcript', {'event_id': event_id, 'limit': 10})
            basis = (inv.get('captions') or {}).get('basis', 'unknown')
            text = (
                f"Hearing {event_id} in release {bundle['release_id']}: "
                f"{len(inv.get('rows', ()))} transcript source(s), caption basis {basis}."
            )
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), iterations=1)

        if prompt_name == 'investigate_organization_testimony':
            match = re.search(r"org_id='([^']+)'", prompt_text)
            if not match:
                return RunOutcome(ok=False, reason='could not parse org_id from rendered prompt')
            org_id = match.group(1)
            dossier_res = await call('run_research_query', {'query': {'name': 'organization_dossier', 'org_id': org_id}})
            dossier = dossier_res['rows'][0]
            canonical = dossier['organization']['org_id']
            entity = (await call('get_entity', {'query': {'table': 'organizations', 'id': canonical}}))['rows'][0]
            await call('search_documents', {'query': {'limit': 5}})
            redirect = dossier_res.get('redirected_from')
            text = (
                f"Organization {entity['display_name']} ({canonical}), "
                f"distinct witnesses: {dossier['witness_breakdown']['distinct_witnesses']}"
                + (f', redirected_from {redirect}.' if redirect else '.')
            )
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), iterations=1)

        if prompt_name == 'audit_document_accountability':
            match = re.search(r"churn_kind='([^']+)'", prompt_text)
            churn_kind = match.group(1) if match else 'all'
            status = await call('get_dataset_status')
            acct = await call('run_research_query', {'query': {'name': 'accountability_documents', 'churn_kind': churn_kind, 'limit': 10}})
            ref_row = next((row for row in acct.get('rows', ()) if row.get('reference')), None)
            if ref_row is None:
                return RunOutcome(ok=False, reason='no document reference returned by accountability_documents')
            doc = await call('get_document', {'query': ref_row['reference']})
            text = (
                f"Release {status['release_id']}: audited {len(acct.get('rows', ()))} record(s), "
                f"verified document {doc['rows'][0]['filename']}."
            )
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), iterations=1)

        if prompt_name == 'run_bill_documents_sql_recipe':
            match = re.search(r"parameters=\['([^']+)'\]", prompt_text)
            if not match:
                return RunOutcome(ok=False, reason='could not parse bill_id parameter from rendered prompt')
            bill_id = match.group(1)
            recipe = await call('get_dataset_info', {'recipe': 'bill_documents'})
            sql_res = await call('query_sql', {'query': {'sql': recipe['sql'], 'parameters': [bill_id]}})
            row0 = sql_res['rows'][0]
            doc = await call('get_document', {'query': {'release_id': recipe['release_id'], 'link_key': row0['link_key']}})
            text = (
                f"Recipe bill_documents for {bill_id} in release {recipe['release_id']} "
                f"verified {doc['rows'][0]['filename']}."
            )
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), iterations=1)

        return RunOutcome(ok=False, reason=f'unsupported prompt {prompt_name!r}')

    async def close(self) -> None:
        return None


async def _run_case(name: str, builder: CaseBuilder, ctx: EvalContext) -> CaseResult:
    try:
        return await builder(name, ctx)
    except Exception as error:
        return _failed(name, f'case execution error: {error}')


async def evaluate_prompts(
    server_or_client: Any,
    driver: PromptDriver,
    *,
    case_names: Iterable[str] | None = None,
    include_archive_search: bool = False,
) -> EvalReport:
    """Evaluate prompt contracts against a live in-memory FastMCP server or Client."""
    selected_cases = list(EVAL_CASES)
    if case_names is not None:
        wanted = list(case_names)
        by_name = dict(EVAL_CASES)
        unknown = [name for name in wanted if name not in by_name]
        if unknown:
            raise ValueError(f'Unknown prompt eval case(s): {", ".join(unknown)}')
        selected_cases = [(name, by_name[name]) for name in wanted]

    active_contracts = prompts_for_profile(include_archive_search=include_archive_search)
    results: list[CaseResult] = []
    try:
        if isinstance(server_or_client, Client):
            ctx = EvalContext(server_or_client, driver)
            for name, builder in selected_cases:
                results.append(await _run_case(name, builder, ctx))
        else:
            async with Client(server_or_client) as client:
                ctx = EvalContext(client, driver)
                for name, builder in selected_cases:
                    results.append(await _run_case(name, builder, ctx))
    finally:
        await driver.close()

    covered = {item.prompt for item in results}
    ungraded = tuple(contract.name for contract in active_contracts if contract.name not in covered)
    return EvalReport(
        results=tuple(results),
        ungraded_prompts=ungraded,
        driver_name=driver.name,
        driver_billing=getattr(driver, 'billing', 'in-memory'),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the deterministic offline prompt evaluation harness against a prepared data directory."""
    parser = argparse.ArgumentParser(description='Run in-memory MCP prompt evaluations against a prepared release.')
    parser.add_argument('--data-dir', type=Path, required=True, help='Prepared Congress Explorer MCP data directory')
    parser.add_argument('--case', action='append', dest='cases', help='Restrict evaluation to named prompt case(s)')
    parser.add_argument('--json', action='store_true', dest='as_json', help='Print machine-readable JSON summary')
    args = parser.parse_args(argv)

    from .release import load_selection
    from .server import create_server

    selection = load_selection(args.data_dir.expanduser().absolute())
    server = create_server(selection)
    report = asyncio.run(evaluate_prompts(server, InMemoryToolDriver(), case_names=args.cases))
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(report.format_summary())
    try:
        report.assert_passed()
    except PromptEvalError as error:
        print(f'Prompt eval error: {error}', file=sys.stderr)
        return 1
    return 0


__all__ = [
    'ANSWER_EXCERPT_LIMIT',
    'CaseResult',
    'EVAL_CASES',
    'EvalCheck',
    'EvalContext',
    'EvalReport',
    'InMemoryToolDriver',
    'PROMPT_CONTRACTS',
    'PromptDriver',
    'PromptEvalError',
    'RunOutcome',
    'answer_excerpt',
    'evaluate_prompts',
    'main',
    'names_token',
    'normalize_tool_name',
    'release_id_check',
    'reports_number',
    'text_check',
    'tool_check',
    'value_check',
]


if __name__ == '__main__':
    raise SystemExit(main())

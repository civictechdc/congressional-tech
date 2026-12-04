"""Deterministic in-memory MCP prompt evaluation harness.

Connects to a real Congress Explorer FastMCP server in-memory, computes exact
ground truth first via direct MCP tool calls, renders each registered prompt
from the server, passes it to a pluggable driver through a recording MCP client
proxy (so tool-call and argument checks grade *observed* protocol calls rather
than trusting driver self-reports), deterministically grades labeled facts, and
refuses 0-graded runs or driver/cleanup failures.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence, Set as AbstractSet
import copy
from dataclasses import dataclass, field, replace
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
    """Raised when a prompt evaluation fails checks, cleanup, or grades zero cases."""


@dataclass(frozen=True, slots=True)
class ObservedToolCall:
    """One completed live MCP tool call observed by ``EvalContext`` during a driver run."""

    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class EvalCheck:
    """One deterministic assertion evaluated against a driver's run outcome."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Driver result graded by the harness.

    ``observed_calls`` is populated by ``EvalContext.run_prompt`` from actual MCP
    wire calls intercepted on the client proxy; graders never rely solely on the
    driver's self-reported ``tools_called``.
    """

    ok: bool
    text: str = ''
    tools_called: frozenset[str] = frozenset()
    observed_calls: tuple[ObservedToolCall, ...] = ()
    facts: Mapping[str, Any] = field(default_factory=dict)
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
    observed_tools: tuple[str, ...] = ()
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
        client: Any,
    ) -> RunOutcome: ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class EvalReport:
    """Aggregate report returned by ``evaluate_prompts``."""

    results: tuple[CaseResult, ...]
    ungraded_prompts: tuple[str, ...]
    driver_name: str
    driver_billing: str = 'in-memory'
    unselected_prompts: tuple[str, ...] = ()
    uncovered_capabilities: tuple[str, ...] = ()
    cleanup_error: str | None = None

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
        if self.unselected_prompts:
            lines.append(f"Unselected prompts: {', '.join(self.unselected_prompts)}.")
        if self.ungraded_prompts:
            lines.append(f"Ungraded prompts: {', '.join(self.ungraded_prompts)}.")
        if self.uncovered_capabilities:
            lines.append(f"Explicitly uncovered capabilities: {', '.join(self.uncovered_capabilities)}.")
        if self.skipped:
            lines.append(f'{self.skipped} case(s) were skipped. A skip is not a pass.')
        if self.cleanup_error:
            lines.append(f'Driver cleanup error: {self.cleanup_error}')
        return '\n'.join(lines)

    def assert_passed(self) -> None:
        """Fail if zero cases were graded, any graded case failed, or driver cleanup failed."""
        if self.graded == 0:
            raise PromptEvalError(
                'prompt eval graded nothing: every case was skipped, so this run says '
                'nothing about any prompt'
            )
        failures = [item.prompt for item in self.results if item.status == 'fail']
        if failures:
            raise PromptEvalError(f"prompt eval failed: {', '.join(failures)}")
        if self.cleanup_error:
            raise PromptEvalError(f'prompt eval driver cleanup failed: {self.cleanup_error}')

    def to_dict(self) -> dict[str, Any]:
        return {
            'driver': self.driver_name,
            'billing': self.driver_billing,
            'passed': self.passed,
            'failed': self.failed,
            'skipped': self.skipped,
            'graded': self.graded,
            'unselected_prompts': list(self.unselected_prompts),
            'ungraded_prompts': list(self.ungraded_prompts),
            'uncovered_capabilities': list(self.uncovered_capabilities),
            'cleanup_error': self.cleanup_error,
            'results': [
                {
                    'prompt': item.prompt,
                    'status': item.status,
                    'reason': item.reason,
                    'observed_tools': list(item.observed_tools),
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


def release_id_check(
    text: str,
    release_id: str,
    *,
    label: str = 'reports release identity',
    facts: Mapping[str, Any] | None = None,
    fact_key: str = 'release_id',
) -> EvalCheck:
    """Require release identity paired with a release label (or structured fact) accepting 64-char hash or 12-char prefix."""
    full = release_id.strip()
    prefix = full[:12]
    fact_val = facts.get(fact_key) if isinstance(facts, Mapping) else None
    fact_ok = isinstance(fact_val, str) and fact_val.strip() in (full, prefix)
    if fact_val is not None:
        ok = fact_ok
    else:
        ok = False
        if full:
            for candidate in (full, prefix):
                if re.search(
                    rf'\brelease(?:_id)?\b[^.\n;]{{0,30}}(?<![A-Za-z0-9_-]){re.escape(candidate)}(?![A-Za-z0-9_-])',
                    text,
                    re.IGNORECASE,
                ):
                    ok = True
                    break
    return EvalCheck(
        name=label,
        ok=ok,
        detail=f'expected labeled release_id {prefix}… (or full 64-char hash)',
    )


def answer_excerpt(text: str, limit: int = ANSWER_EXCERPT_LIMIT) -> str:
    trimmed = text.strip()
    if len(trimmed) <= limit:
        return trimmed
    cut = len(trimmed) - limit
    return f'{trimmed[:limit]}… ({cut} more characters)'


def _argument_matches(call_args: Mapping[str, Any], required_args: Mapping[str, Any]) -> bool:
    nested = call_args.get('query') if isinstance(call_args.get('query'), Mapping) else {}
    for key, expected in required_args.items():
        if key in call_args and call_args[key] == expected:
            continue
        if key in nested and nested[key] == expected:
            continue
        return False
    return True


def tool_check(
    observed: Sequence[ObservedToolCall] | AbstractSet[str],
    tool: str,
    *,
    required_args: Mapping[str, Any] | None = None,
    require_success: bool = True,
) -> EvalCheck:
    """Verify a completed observed MCP tool call (and optional key arguments).

    When ``observed`` is a sequence of ``ObservedToolCall`` (as supplied by
    ``EvalContext``), checks real intercepted wire calls after completion and
    refuses errored calls when ``require_success=True`` (default).
    """
    calls: list[ObservedToolCall] = []
    for item in observed:
        if isinstance(item, ObservedToolCall):
            calls.append(
                ObservedToolCall(
                    name=normalize_tool_name(item.name),
                    arguments=item.arguments,
                    is_error=item.is_error,
                )
            )
        else:
            calls.append(ObservedToolCall(name=normalize_tool_name(str(item)), arguments={}, is_error=False))
    matching = [call for call in calls if call.name == tool and (not require_success or not call.is_error)]
    if not matching:
        seen = ', '.join(sorted({f'{call.name}(error)' if call.is_error else call.name for call in calls})) or 'none'
        return EvalCheck(name=f'calls {tool}', ok=False, detail=f'observed MCP tool calls: {seen}')
    if required_args:
        arg_ok = any(_argument_matches(call.arguments, required_args) for call in matching)
        return EvalCheck(
            name=f'calls {tool}',
            ok=arg_ok,
            detail=(
                f'observed {tool} with required args {dict(required_args)}'
                if arg_ok
                else f'observed {tool} calls {[dict(c.arguments) for c in matching]} did not match {dict(required_args)}'
            ),
        )
    return EvalCheck(
        name=f'calls {tool}',
        ok=True,
        detail=f"observed MCP tool calls: {', '.join(sorted({call.name for call in calls}))}",
    )


def value_check(text: str, expected: int | float, *, label: str = 'reports the computed value') -> EvalCheck:
    token = str(expected) if isinstance(expected, float) and not expected.is_integer() else str(int(expected))
    return EvalCheck(
        name=label,
        ok=reports_number(text, expected),
        detail=f'expected answer to report {token} as its own number',
    )


def labeled_value_check(
    text: str,
    label_pattern: str,
    expected: int | float,
    *,
    label: str,
    facts: Mapping[str, Any] | None = None,
    fact_key: str | None = None,
) -> EvalCheck:
    """Require ``expected`` uniquely paired with its semantic label (or exact structured fact).

    Parses forward ``label <value>`` pairs first and rejects conflicts so neither
    ``Roll call yea 999 nay 220`` nor ``Roll call nay 220 yea 999`` can satisfy
    ``yea=220``. Backward ``<value> label`` pairs are accepted only when no
    forward pair exists and the number starts at a clause/list boundary rather
    than immediately following a competing word/label.
    """
    if isinstance(expected, bool):
        return EvalCheck(name=label, ok=False, detail='boolean is not a numeric value')
    token = str(expected) if isinstance(expected, float) and not expected.is_integer() else str(int(expected))
    if facts is not None and fact_key and fact_key in facts:
        actual = facts[fact_key]
        ok = (not isinstance(actual, bool)) and actual == expected
        return EvalCheck(
            name=label,
            ok=ok,
            detail=f'expected structured fact {fact_key}={token} (got {actual!r})',
        )
    normalized = re.sub(r'(?<=\d)[,_](?=\d)', '', text)
    # Preserve leading minus signs on signed numbers: never consume '-' immediately preceding a digit as separator.
    forward_values = [
        m.group(1)
        for m in re.finditer(
            rf'(?:{label_pattern})(?:[\s:=]|-(?!\d)){{0,12}}(?:(?:is|are|was|were|total(?:ed|s)?|of|recorded|equals?)\s+){{0,2}}(-?\d+(?:\.\d+)?)(?!\d|\.\d)',
            normalized,
            re.IGNORECASE,
        )
    ]
    if forward_values:
        ok = token in forward_values and all(val == token for val in forward_values)
    else:
        backward_values = [
            m.group(1)
            for m in re.finditer(
                rf'(?:^|[,;:(\n]|\band)\s*(-?\d+(?:\.\d+)?)(?!\d|\.\d)[\s,-]{{0,4}}(?:{label_pattern})',
                normalized,
                re.IGNORECASE,
            )
        ]
        ok = bool(backward_values) and token in backward_values and all(val == token for val in backward_values)
    return EvalCheck(
        name=label,
        ok=ok,
        detail=f'expected labeled numeric value {token} directly paired with /{label_pattern}/',
    )


_ACTION_COUNT_LABEL_RE = r'\bactions?(?:\s+(?:recorded\b|sampled\b(?:\s*\([^)]*\))?|count\b)|\b)'
_SAMPLING_QUALIFIER_PHRASE_RE = r'(?:sampled|first[\s-]+page|limit\s*=?\s*50|truncated)'


def sampled_action_count_check(
    text: str,
    expected_count: int,
    *,
    label: str = 'qualifies sampled action total',
    facts: Mapping[str, Any] | None = None,
) -> EvalCheck:
    """Require the sampling qualifier to modify the action-count phrase itself (never an unrelated clause)."""
    if facts is not None and 'action_count_sampled' in facts:
        ok = facts['action_count_sampled'] is True and facts.get('action_count') == expected_count
        return EvalCheck(
            name=label,
            ok=ok,
            detail=f'expected structured fact action_count_sampled=True with action_count={expected_count}',
        )
    normalized = re.sub(r'(?<=\d)[,_](?=\d)', '', text)
    num_pat = rf'(?<![\d.-]){re.escape(str(expected_count))}(?!\d|\.\d)'
    # Pattern A: qualifier directly inside the action-count phrase before the count, e.g.
    # "Actions sampled (first page, limit 50): 3" or "First-page actions: 3".
    before_count = re.search(
        rf'(?:\b{_SAMPLING_QUALIFIER_PHRASE_RE}\b[\s,-]{{1,8}}\bactions?\b|\bactions?\b[\s:(,-]{{1,6}}(?:[^.,;!\n()]|\([^)]*\)){{0,32}}\b{_SAMPLING_QUALIFIER_PHRASE_RE}\b(?:\s*\([^)]*\))?)(?:[\s:=]|-(?!\d)){{0,12}}(?:(?:is|are|was|were|total(?:ed|s)?|of|recorded|equals?)\s+){{0,2}}{num_pat}',
        normalized,
        re.IGNORECASE,
    )
    # Pattern B: qualifier directly modifying the reported action count right after the number, e.g.
    # "Actions recorded: 3 (first page, limit 50)" or "3 sampled actions".
    after_count = re.search(
        rf'(?:\bactions?(?:\s+(?:recorded|count))?(?:[\s:=]|-(?!\d)){{1,8}}{num_pat}\s*\([^)]*\b{_SAMPLING_QUALIFIER_PHRASE_RE}\b[^)]*\)|(?:^|[,;:(\n]|\band)\s*{num_pat}\s+\b{_SAMPLING_QUALIFIER_PHRASE_RE}\b\s+\bactions?\b)',
        normalized,
        re.IGNORECASE,
    )
    ok = bool(before_count or after_count)
    return EvalCheck(
        name=label,
        ok=ok,
        detail='expected sampling qualifier (sampled / first page / limit 50) directly bound to the action-count phrase',
    )


def labeled_token_check(
    text: str,
    label_pattern: str,
    expected: str,
    *,
    label: str,
    facts: Mapping[str, Any] | None = None,
    fact_key: str | None = None,
) -> EvalCheck:
    """Require ``expected`` identifier/token directly paired with its semantic label (or exact structured fact)."""
    clean = expected.strip()
    if facts is not None and fact_key and fact_key in facts:
        actual = str(facts[fact_key]).strip()
        ok = bool(clean) and actual.lower() == clean.lower()
        return EvalCheck(
            name=label,
            ok=ok,
            detail=f'expected structured fact {fact_key}={clean!r} (got {actual!r})',
        )
    if not clean:
        return EvalCheck(name=label, ok=False, detail='empty expected token')
    if re.fullmatch(r'[A-Za-z0-9_.-]+', clean):
        tok_pat = rf'(?<![A-Za-z0-9_-]){re.escape(clean)}(?![A-Za-z0-9_-])'
        any_tok = r'([A-Za-z0-9_.-]+)'
    else:
        tok_pat = re.escape(clean)
        any_tok = None
    forward_match = re.search(
        rf'(?:{label_pattern})[\s:=\'\"-]{{0,12}}(?:(?:is|was|for|of)\s+)?{tok_pat}',
        text,
        re.IGNORECASE,
    )
    if forward_match:
        ok = True
    elif any_tok is not None and re.search(
        rf'(?:{label_pattern})[\s:=\'\"-]{{0,12}}(?:(?:is|was|for|of)\s+)?{any_tok}',
        text,
        re.IGNORECASE,
    ):
        # Forward label already binds a different token -> do not let backward match steal an adjacent label's token.
        ok = False
    else:
        backward_match = re.search(
            rf'(?:^|[,;:(\n]|\band)\s*{tok_pat}[\s,-]{{0,6}}(?:{label_pattern})',
            text,
            re.IGNORECASE,
        )
        ok = bool(backward_match)
    return EvalCheck(
        name=label,
        ok=ok,
        detail=f'expected {clean!r} directly paired with /{label_pattern}/',
    )


def text_check(text: str, expected: str, *, label: str) -> EvalCheck:
    return EvalCheck(
        name=label,
        ok=names_token(text, expected),
        detail=f'expected answer to include {expected!r}',
    )


def _graded(prompt: str, outcome: RunOutcome, checks: Sequence[EvalCheck]) -> CaseResult:
    check_tuple = tuple(checks)
    observed = tuple(sorted({normalize_tool_name(call.name) for call in outcome.observed_calls}))
    return CaseResult(
        prompt=prompt,
        status='pass' if all(check.ok for check in check_tuple) else 'fail',
        checks=check_tuple,
        observed_tools=observed,
        answer=outcome.text,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        iterations=outcome.iterations,
        cost_usd=outcome.cost_usd,
    )


def _failed(prompt: str, reason: str, outcome: RunOutcome | None = None) -> CaseResult:
    observed = (
        tuple(sorted({normalize_tool_name(call.name) for call in outcome.observed_calls}))
        if outcome
        else ()
    )
    return CaseResult(
        prompt=prompt,
        status='fail',
        checks=(),
        observed_tools=observed,
        reason=reason,
        answer=outcome.text if outcome else '',
        input_tokens=outcome.input_tokens if outcome else 0,
        output_tokens=outcome.output_tokens if outcome else 0,
        iterations=outcome.iterations if outcome else 0,
        cost_usd=outcome.cost_usd if outcome else 0.0,
    )


def _skipped(prompt: str, reason: str, outcome: RunOutcome | None = None) -> CaseResult:
    observed = (
        tuple(sorted({normalize_tool_name(call.name) for call in outcome.observed_calls}))
        if outcome
        else ()
    )
    return CaseResult(
        prompt=prompt,
        status='skipped',
        checks=(),
        observed_tools=observed,
        reason=reason,
        input_tokens=outcome.input_tokens if outcome else 0,
        output_tokens=outcome.output_tokens if outcome else 0,
        iterations=outcome.iterations if outcome else 0,
        cost_usd=outcome.cost_usd if outcome else 0.0,
    )


class _RecordingClient:
    """Proxy around a FastMCP ``Client`` that records immutable snapshots of completed tool calls."""

    def __init__(self, inner: Client):
        self._inner = inner
        self.calls: list[ObservedToolCall] = []

    async def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, **kwargs: Any) -> Any:
        args_snapshot = copy.deepcopy(dict(arguments or {}))
        wire_args = copy.deepcopy(args_snapshot)
        result = await self._inner.call_tool(name, wire_args, **kwargs)
        self.calls.append(
            ObservedToolCall(
                name=normalize_tool_name(name),
                arguments=args_snapshot,
                is_error=bool(getattr(result, 'is_error', False)),
            )
        )
        return result

    async def call_tool_mcp(self, name: str, arguments: Mapping[str, Any] | None = None, **kwargs: Any) -> Any:
        args_snapshot = copy.deepcopy(dict(arguments or {}))
        wire_args = copy.deepcopy(args_snapshot)
        result = await self._inner.call_tool_mcp(name, wire_args, **kwargs)
        self.calls.append(
            ObservedToolCall(
                name=normalize_tool_name(name),
                arguments=args_snapshot,
                is_error=bool(getattr(result, 'is_error', False)),
            )
        )
        return result

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._inner, attr)


class EvalContext:
    """Direct in-memory MCP client wrapper used by case builders to compute ground truth."""

    def __init__(self, client: Client, driver: PromptDriver, *, prompt_transform: Callable[[str, str], str] | None = None):
        self.client = client
        self.driver = driver
        self._prompt_transform = prompt_transform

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
        if self._prompt_transform is not None:
            prompt_text = self._prompt_transform(prompt_name, prompt_text)
        recorder = _RecordingClient(self.client)
        outcome = await self.driver.run(prompt_name, prompt_text, user_message, recorder)
        return replace(outcome, observed_calls=tuple(recorder.calls))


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
        tool_check(outcome.observed_calls, 'get_entity', required_args={'table': 'bills', 'id': bill_id}),
        tool_check(outcome.observed_calls, 'get_bill_actions', required_args={'bill_id': bill_id}),
        tool_check(outcome.observed_calls, 'get_roll_calls', required_args={'bill_id': bill_id}),
        tool_check(outcome.observed_calls, 'search_documents', required_args={'measure_key': bill_id}),
        labeled_token_check(outcome.text, r'\bbill\b', bill_id, label='names bill_id', facts=outcome.facts, fact_key='bill_id'),
    ]
    title = bill_row.get('title')
    if isinstance(title, str) and title.strip():
        checks.append(text_check(outcome.text, title, label='reports bill title'))
    if actions.get('rows'):
        is_truncated = bool(actions.get('next_cursor'))
        action_label = 'reports sampled action count (limit=50)' if is_truncated else 'reports action count'
        checks.append(
            labeled_value_check(
                outcome.text,
                _ACTION_COUNT_LABEL_RE,
                len(actions['rows']),
                label=action_label,
                facts=outcome.facts,
                fact_key='action_count',
            )
        )
        if is_truncated:
            checks.append(
                sampled_action_count_check(
                    outcome.text,
                    len(actions['rows']),
                    facts=outcome.facts,
                )
            )
    if votes.get('rows'):
        first_vote = votes['rows'][0]
        if first_vote.get('vote_id'):
            checks.append(
                labeled_token_check(
                    outcome.text,
                    r'\b(?:roll\s*call|vote(?:_id)?)\b',
                    str(first_vote['vote_id']),
                    label='names recorded vote_id',
                    facts=outcome.facts,
                    fact_key='vote_id',
                )
            )
        if isinstance(first_vote.get('yea'), int):
            checks.append(
                labeled_value_check(
                    outcome.text,
                    r'\byea(?:s)?\b',
                    first_vote['yea'],
                    label='reports yea tally',
                    facts=outcome.facts,
                    fact_key='yea',
                )
            )
    if docs.get('rows') and docs['rows'][0].get('filename'):
        checks.append(
            labeled_token_check(
                outcome.text,
                r'\b(?:linked\s+)?document\b',
                str(docs['rows'][0]['filename']),
                label='names linked document filename',
                facts=outcome.facts,
                fact_key='filename',
            )
        )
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
        tool_check(outcome.observed_calls, 'get_hearing_bundle', required_args={'event_id': int(event_id)}),
        tool_check(outcome.observed_calls, 'get_transcript', required_args={'event_id': int(event_id)}),
        labeled_value_check(
            outcome.text,
            r'\b(?:hearing|event_id)\b',
            int(event_id),
            label='reports event_id',
            facts=outcome.facts,
            fact_key='event_id',
        ),
        release_id_check(outcome.text, bundle['release_id'], facts=outcome.facts),
    ]
    captions = inventory.get('captions') or {}
    if isinstance(captions.get('basis'), str) and captions['basis']:
        checks.append(
            labeled_token_check(
                outcome.text,
                r'\bcaption\s+(?:coverage\s+)?basis\b',
                captions['basis'],
                label='reports caption coverage basis',
                facts=outcome.facts,
                fact_key='caption_basis',
            )
        )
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
            {'query': {'sql': 'SELECT old_org_id, org_id FROM organization_redirects WHERE org_id IS NOT NULL ORDER BY old_org_id LIMIT 1'}},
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
        tool_check(
            outcome.observed_calls,
            'run_research_query',
            required_args={'name': 'organization_dossier', 'org_id': query_org_id},
        ),
        tool_check(outcome.observed_calls, 'get_entity', required_args={'table': 'organizations', 'id': canonical_id}),
        text_check(outcome.text, canonical_id, label='reports canonical org_id'),
        text_check(outcome.text, display_name, label='reports organization display_name'),
        labeled_value_check(
            outcome.text,
            r'\b(?:distinct\s+)?witness(?:es|(?:\s+appearances?))?\b',
            distinct_witnesses,
            label='reports distinct witness count',
            facts=outcome.facts,
            fact_key='distinct_witnesses',
        ),
    ]
    if expected_redirect_from:
        checks.append(
            labeled_token_check(
                outcome.text,
                r'\bredirected(?:_from|\s+from)\b',
                expected_redirect_from,
                label='reports redirected_from org_id',
                facts=outcome.facts,
                fact_key='redirected_from',
            )
        )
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
        return _skipped(name, 'first 10 accountability_documents rows were empty in selected release')
    first_with_ref = next((row for row in rows if row.get('reference')), None)
    if first_with_ref is None:
        return _skipped(name, 'sampled accountability_documents rows had no document reference to verify')
    doc = await ctx.call_tool('get_document', {'query': first_with_ref['reference']})
    filename = str(doc['rows'][0]['filename'])

    outcome = await ctx.run_prompt(
        name,
        {'churn_kind': 'all'},
        'Audit removed, retired, recovered, and multi-edition documents in this release.',
    )
    if not outcome.ok:
        return _failed(name, outcome.reason or 'driver returned no answer', outcome)

    sampled_ref = first_with_ref['reference']
    doc_required_args = {
        k: sampled_ref[k]
        for k in ('link_key', 'release_id')
        if isinstance(sampled_ref, Mapping) and k in sampled_ref
    }
    checks = [
        tool_check(outcome.observed_calls, 'get_dataset_status'),
        tool_check(
            outcome.observed_calls,
            'run_research_query',
            required_args={'name': 'accountability_documents', 'churn_kind': 'all'},
        ),
        tool_check(outcome.observed_calls, 'get_document', required_args=doc_required_args or None),
        release_id_check(outcome.text, release_id, label='reports release_id', facts=outcome.facts),
        labeled_token_check(
            outcome.text,
            r'\b(?:verified\s+)?document\b',
            filename,
            label='reports audited document filename',
            facts=outcome.facts,
            fact_key='filename',
        ),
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
        return _skipped(name, f'first {len(bill_rows)} sampled bill(s) returned no bill_documents recipe rows')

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
        tool_check(outcome.observed_calls, 'get_dataset_info', required_args={'recipe': 'bill_documents'}),
        tool_check(outcome.observed_calls, 'query_sql', required_args={'sql': recipe['sql'], 'parameters': [chosen_bill]}),
        tool_check(
            outcome.observed_calls,
            'get_document',
            required_args={'release_id': info['release_id'], 'link_key': matched_row['link_key']},
        ),
        labeled_token_check(
            outcome.text,
            r'\b(?:recipe\s+bill_documents\s+for|bill(?:_id)?)\b',
            chosen_bill,
            label='names bill_id',
            facts=outcome.facts,
            fact_key='bill_id',
        ),
        labeled_token_check(
            outcome.text,
            r'\b(?:verified(?:\s+document)?|document)\b',
            filename,
            label='reports verified document filename',
            facts=outcome.facts,
            fact_key='filename',
        ),
        release_id_check(outcome.text, info['release_id'], label='reports release_id', facts=outcome.facts),
    ]
    return _graded(name, outcome, checks)


EVAL_CASES: tuple[tuple[str, CaseBuilder], ...] = (
    ('research_bill_dossier', _research_bill_dossier_case),
    ('inspect_hearing_dossier', _inspect_hearing_dossier_case),
    ('investigate_organization_testimony', _investigate_organization_testimony_case),
    ('audit_document_accountability', _audit_document_accountability_case),
    ('run_bill_documents_sql_recipe', _run_bill_documents_sql_recipe_case),
)


def _prompt_instructs_tool(prompt_text: str, tool_name: str) -> bool:
    return bool(re.search(rf'(?<![A-Za-z0-9_]){re.escape(tool_name)}(?![A-Za-z0-9_])', prompt_text))


class InMemoryToolDriver:
    """Deterministic offline driver that follows rendered prompt instructions over MCP.

    Only invokes tools actually named in the rendered ``prompt_text``, so mutating
    or corrupting a prompt contract's tool references or argument templates causes
    evaluation checks to fail deterministically.
    """

    name = 'in-memory-deterministic'
    billing = 'offline-deterministic'

    async def run(
        self,
        prompt_name: str,
        prompt_text: str,
        user_message: str,
        client: Any,
    ) -> RunOutcome:
        called: set[str] = set()

        async def call_if_instructed(tool_name: str, args: Mapping[str, Any] | None = None) -> Any | None:
            if not _prompt_instructs_tool(prompt_text, tool_name):
                return None
            called.add(tool_name)
            res = await client.call_tool(tool_name, dict(args or {}), raise_on_error=False)
            if getattr(res, 'is_error', False):
                return None
            return res.data

        if prompt_name == 'research_bill_dossier':
            table_match = re.search(r"table='([^']+)'", prompt_text)
            id_match = re.search(r"id='([^']+)'", prompt_text)
            measure_match = re.search(r"measure_key='([^']+)'", prompt_text)
            if not id_match:
                return RunOutcome(ok=False, reason='could not parse bill_id from rendered prompt')
            table_name = table_match.group(1) if table_match else ''
            bill_id = id_match.group(1)
            bill_res = (
                await call_if_instructed('get_entity', {'query': {'table': table_name, 'id': bill_id}})
                if table_name
                else None
            )
            actions = await call_if_instructed('get_bill_actions', {'query': {'bill_id': bill_id, 'limit': 50}})
            votes = await call_if_instructed('get_roll_calls', {'query': {'bill_id': bill_id, 'limit': 50}})
            docs = (
                await call_if_instructed('search_documents', {'query': {'measure_key': measure_match.group(1), 'limit': 10}})
                if measure_match
                else None
            )
            bill = (bill_res.get('rows') or [{}])[0] if bill_res else {}
            parts = [f"Bill {bill_id}: {bill.get('title', '')}."]
            facts: dict[str, Any] = {'bill_id': bill_id}
            if actions is not None:
                action_count = len(actions.get('rows', ()))
                facts['action_count'] = action_count
                facts['action_count_sampled'] = bool(actions.get('next_cursor'))
                if actions.get('next_cursor'):
                    parts.append(f'Actions sampled (first page, limit 50): {action_count}.')
                else:
                    parts.append(f'Actions recorded: {action_count}.')
            if votes and votes.get('rows'):
                v0 = votes['rows'][0]
                facts['vote_id'] = v0.get('vote_id')
                facts['yea'] = v0.get('yea')
                parts.append(f"Roll call {v0.get('vote_id')} yea {v0.get('yea')} nay {v0.get('nay')}.")
            if docs and docs.get('rows'):
                facts['filename'] = docs['rows'][0].get('filename')
                parts.append(f"Linked document: {docs['rows'][0].get('filename')}.")
            return RunOutcome(ok=True, text=' '.join(parts), tools_called=frozenset(called), facts=facts, iterations=1)

        if prompt_name == 'inspect_hearing_dossier':
            bundle_match = re.search(r'get_hearing_bundle\b[^.\n]*?event_id=(\d+)', prompt_text)
            transcript_match = re.search(r'get_transcript\b[^.\n]*?event_id=(\d+)', prompt_text)
            if not (bundle_match or transcript_match):
                return RunOutcome(ok=False, reason='could not parse tool-specific event_id from rendered prompt')
            bundle_event_id = int(bundle_match.group(1)) if bundle_match else None
            transcript_event_id = int(transcript_match.group(1)) if transcript_match else None
            bundle = (
                await call_if_instructed('get_hearing_bundle', {'event_id': bundle_event_id, 'limit': 10})
                if bundle_event_id is not None
                else None
            )
            inv = (
                await call_if_instructed('get_transcript', {'event_id': transcript_event_id, 'limit': 10})
                if transcript_event_id is not None
                else None
            )
            release_id = bundle['release_id'] if bundle else ''
            basis = ((inv or {}).get('captions') or {}).get('basis', 'unknown')
            reported_event_id = bundle_event_id if bundle_event_id is not None else transcript_event_id
            text = (
                f"Hearing {reported_event_id} in release {release_id}: "
                f"{len((inv or {}).get('rows', ()))} transcript source(s), caption basis {basis}."
            )
            facts = {'event_id': reported_event_id, 'release_id': release_id, 'caption_basis': basis}
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), facts=facts, iterations=1)

        if prompt_name == 'investigate_organization_testimony':
            match = re.search(r"org_id='([^']+)'", prompt_text)
            if not match:
                return RunOutcome(ok=False, reason='could not parse org_id from rendered prompt')
            org_id = match.group(1)
            dossier_res = await call_if_instructed(
                'run_research_query',
                {'query': {'name': 'organization_dossier', 'org_id': org_id}},
            )
            if not dossier_res or not dossier_res.get('rows'):
                return RunOutcome(ok=True, text=f'Organization {org_id} could not be queried.', tools_called=frozenset(called), iterations=1)
            dossier = dossier_res['rows'][0]
            canonical = dossier['organization']['org_id']
            entity_res = await call_if_instructed('get_entity', {'query': {'table': 'organizations', 'id': canonical}})
            entity = (entity_res.get('rows') or [{}])[0] if entity_res else dossier['organization']
            await call_if_instructed('search_documents', {'query': {'limit': 5}})
            redirect = dossier_res.get('redirected_from')
            distinct = dossier['witness_breakdown']['distinct_witnesses']
            text = (
                f"Organization {entity.get('display_name', '')} ({canonical}), "
                f'distinct witnesses: {distinct}'
                + (f', redirected_from {redirect}.' if redirect else '.')
            )
            facts = {'canonical_org_id': canonical, 'distinct_witnesses': distinct}
            if redirect:
                facts['redirected_from'] = redirect
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), facts=facts, iterations=1)

        if prompt_name == 'audit_document_accountability':
            match = re.search(r"churn_kind='([^']+)'", prompt_text)
            churn_kind = match.group(1) if match else 'all'
            status = await call_if_instructed('get_dataset_status')
            acct = await call_if_instructed(
                'run_research_query',
                {'query': {'name': 'accountability_documents', 'churn_kind': churn_kind, 'limit': 10}},
            )
            ref_row = next((row for row in (acct or {}).get('rows', ()) if row.get('reference')), None)
            doc = await call_if_instructed('get_document', {'query': ref_row['reference']}) if ref_row else None
            release_id = status['release_id'] if status else ''
            filename = doc['rows'][0]['filename'] if doc and doc.get('rows') else ''
            text = (
                f"Release {release_id}: audited {len((acct or {}).get('rows', ()))} record(s), "
                f'verified document {filename}.'
            )
            facts = {'release_id': release_id, 'filename': filename}
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), facts=facts, iterations=1)

        if prompt_name == 'run_bill_documents_sql_recipe':
            recipe_match = re.search(r"recipe='([^']+)'", prompt_text)
            param_match = re.search(r"parameters=\['([^']+)'\]", prompt_text)
            if not param_match:
                return RunOutcome(ok=False, reason='could not parse bill_id parameter from rendered prompt')
            bill_id = param_match.group(1)
            recipe_name = recipe_match.group(1) if recipe_match else ''
            recipe = await call_if_instructed('get_dataset_info', {'recipe': recipe_name}) if recipe_name else None
            sql_res = (
                await call_if_instructed('query_sql', {'query': {'sql': recipe['sql'], 'parameters': [bill_id]}})
                if recipe and recipe.get('sql')
                else None
            )
            row0 = sql_res['rows'][0] if sql_res and sql_res.get('rows') else None
            doc = (
                await call_if_instructed('get_document', {'query': {'release_id': recipe['release_id'], 'link_key': row0['link_key']}})
                if recipe and row0
                else None
            )
            release_id = recipe['release_id'] if recipe else ''
            filename = doc['rows'][0]['filename'] if doc and doc.get('rows') else ''
            text = (
                f'Recipe {recipe_name} for {bill_id} in release {release_id} '
                f'verified document {filename}.'
            )
            facts = {'bill_id': bill_id, 'release_id': release_id, 'filename': filename}
            return RunOutcome(ok=True, text=text, tools_called=frozenset(called), facts=facts, iterations=1)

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
    prompt_transform: Callable[[str, str], str] | None = None,
) -> EvalReport:
    """Evaluate prompt contracts against a live in-memory FastMCP server or Client.

    Always closes ``driver`` (even if ``case_names`` validation raises). If
    ``driver.close()`` fails after cases complete, the completed verdicts are
    preserved in the returned ``EvalReport`` with ``cleanup_error`` populated.
    """
    results: list[CaseResult] = []
    cleanup_error: str | None = None
    active_contracts = prompts_for_profile(include_archive_search=include_archive_search)
    had_primary_error = False

    try:
        selected_cases = list(EVAL_CASES)
        if case_names is not None:
            wanted = list(case_names)
            by_name = dict(EVAL_CASES)
            unknown = [name for name in wanted if name not in by_name]
            if unknown:
                raise ValueError(f'Unknown prompt eval case(s): {", ".join(unknown)}')
            selected_cases = [(name, by_name[name]) for name in wanted]

        if isinstance(server_or_client, Client):
            ctx = EvalContext(server_or_client, driver, prompt_transform=prompt_transform)
            for name, builder in selected_cases:
                results.append(await _run_case(name, builder, ctx))
        else:
            async with Client(server_or_client) as client:
                ctx = EvalContext(client, driver, prompt_transform=prompt_transform)
                for name, builder in selected_cases:
                    results.append(await _run_case(name, builder, ctx))
    except BaseException:
        had_primary_error = True
        raise
    finally:
        try:
            await driver.close()
        except Exception as error:
            if not had_primary_error:
                detail = str(error).strip()
                cleanup_error = f'{type(error).__name__}: {detail}' if detail else type(error).__name__

    attempted = {item.prompt for item in results}
    graded_names = {item.prompt for item in results if item.status in ('pass', 'fail')}
    unselected = tuple(contract.name for contract in active_contracts if contract.name not in attempted)
    ungraded = tuple(contract.name for contract in active_contracts if contract.name not in graded_names)

    observed_all = {tool for item in results for tool in item.observed_tools}
    uncovered: list[str] = []
    if 'resolve_citation' not in observed_all:
        uncovered.append('resolve_citation')
    if include_archive_search and 'search_archived_passages' not in graded_names:
        uncovered.append('search_archived_passages')

    return EvalReport(
        results=tuple(results),
        unselected_prompts=unselected,
        ungraded_prompts=ungraded,
        uncovered_capabilities=tuple(uncovered),
        driver_name=driver.name,
        driver_billing=getattr(driver, 'billing', 'in-memory'),
        cleanup_error=cleanup_error,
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
    'ObservedToolCall',
    'PROMPT_CONTRACTS',
    'PromptDriver',
    'PromptEvalError',
    'RunOutcome',
    'answer_excerpt',
    'evaluate_prompts',
    'labeled_token_check',
    'labeled_value_check',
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

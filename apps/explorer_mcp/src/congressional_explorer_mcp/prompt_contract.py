"""Compiled PromptContract and tool_ref guard against prompt-to-tool-name drift.

Prompts and server instructions name tools in prose, which silently rots when a
tool is renamed, removed, or dropped from the text. Each PromptContract declares
the exact tools it uses and builds its text through ``tool_ref``, so drift in
either direction (undeclared tool, unregistered tool, unused declaration, or
dropped argument) fails deterministically.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass
import inspect
import re
from typing import Any, Literal

from .api_surface import MANIFEST_ALL_TOOLS, MANIFEST_LOCAL_TOOLS

ToolRef = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class PromptArg:
    """One named string argument accepted by a PromptContract."""

    name: str
    description: str
    required: bool = True
    default: str | None = None


@dataclass(frozen=True, slots=True)
class PromptContract:
    """Declarative prompt specification whose prose is compiled through ``tool_ref``."""

    name: str
    title: str
    description: str
    args: tuple[PromptArg, ...]
    tools: tuple[str, ...]
    builder: Callable[[Mapping[str, str], ToolRef], str]
    profile: Literal['local', 'archive_search'] = 'local'


@dataclass(frozen=True, slots=True)
class ContractDrift:
    """Bidirectional drift report between a PromptContract, its rendered text, and registered tools."""

    unknown_tools: tuple[str, ...]
    unused_tools: tuple[str, ...]
    undeclared_mentioned_tools: tuple[str, ...]
    missing_args: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not (
            self.unknown_tools
            or self.unused_tools
            or self.undeclared_mentioned_tools
            or self.missing_args
        )


def tool_ref(
    declared: Sequence[str],
    *,
    allowed: AbstractSet[str] | None = None,
    used: set[str] | None = None,
) -> ToolRef:
    """Return a resolver that emits declared tool names and refuses undeclared ones."""
    declared_set = frozenset(declared)

    def resolve(name: str) -> str:
        if name not in declared_set:
            raise ValueError(f'Prompt text names tool {name!r}, which the prompt does not declare')
        if allowed is not None and name not in allowed:
            raise ValueError(f'Prompt text names tool {name!r}, which the server does not register')
        if used is not None:
            used.add(name)
        return name

    return resolve


def _resolve_args(contract: PromptContract, raw_args: Mapping[str, str] | None) -> dict[str, str]:
    provided = dict(raw_args or {})
    spec_by_name = {arg.name: arg for arg in contract.args}
    unknown_keys = sorted(set(provided) - set(spec_by_name))
    if unknown_keys:
        raise ValueError(f'Prompt {contract.name!r} received unknown argument(s): {", ".join(unknown_keys)}')
    resolved: dict[str, str] = {}
    for arg in contract.args:
        raw = provided.get(arg.name)
        if raw is None:
            if arg.required:
                raise ValueError(f'Prompt {contract.name!r} requires argument {arg.name!r}')
            resolved[arg.name] = '' if arg.default is None else str(arg.default)
            continue
        if not isinstance(raw, str):
            raise ValueError(f'Prompt {contract.name!r} argument {arg.name!r} must be a string')
        cleaned = raw.strip()
        if arg.required and not cleaned:
            raise ValueError(f'Prompt {contract.name!r} argument {arg.name!r} must be non-empty')
        resolved[arg.name] = cleaned
    return resolved


def render_prompt(
    contract: PromptContract,
    args: Mapping[str, str] | None = None,
    *,
    allowed_tools: AbstractSet[str] | None = None,
) -> str:
    """Render a PromptContract's text, refusing any undeclared tool or invalid argument."""
    resolved = _resolve_args(contract, args)
    return contract.builder(resolved, tool_ref(contract.tools, allowed=allowed_tools))


def sample_args(contract: PromptContract) -> dict[str, str]:
    """Supply deterministic non-empty argument values for contract drift validation."""
    values: dict[str, str] = {}
    for arg in contract.args:
        if arg.default is not None and arg.default.strip():
            values[arg.name] = arg.default
        else:
            values[arg.name] = f'sample-{arg.name}'
    return values


def _mentions_identifier(text: str, identifier: str) -> bool:
    return bool(re.search(rf'(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])', text))


def diff_prompt_contract(
    contract: PromptContract,
    args: Mapping[str, str] | None = None,
    *,
    registered: AbstractSet[str] | None = None,
    known_tools: AbstractSet[str] | None = None,
) -> ContractDrift:
    """Check a PromptContract for unregistered, unused, or unguarded tool references and dropped args."""
    if registered is None:
        registered = MANIFEST_ALL_TOOLS if contract.profile == 'archive_search' else MANIFEST_LOCAL_TOOLS
    all_known = set(MANIFEST_ALL_TOOLS) | set(registered)
    if known_tools is not None:
        all_known |= set(known_tools)

    resolved = _resolve_args(contract, sample_args(contract) if args is None else args)
    used: set[str] = set()
    rendered = contract.builder(resolved, tool_ref(contract.tools, used=used))

    declared_set = set(contract.tools)
    unknown_tools = tuple(sorted({name for name in contract.tools if name not in registered}))
    unused_tools = tuple(sorted({
        name for name in contract.tools
        if name not in used or not _mentions_identifier(rendered, name)
    }))
    undeclared_mentioned = tuple(sorted({
        name for name in all_known
        if name not in declared_set and _mentions_identifier(rendered, name)
    }))
    missing_args = tuple(sorted(
        key for key, value in resolved.items()
        if value and value not in rendered
    ))
    return ContractDrift(
        unknown_tools=unknown_tools,
        unused_tools=unused_tools,
        undeclared_mentioned_tools=undeclared_mentioned,
        missing_args=missing_args,
    )


def _server_instructions_text(tool: ToolRef, *, include_archive_search: bool) -> str:
    if include_archive_search:
        text_tools = (
            f"Use {tool('search_docs')} for archive document text and {tool('read_section')} to open the cited page. "
            f"Use {tool('search_text')} for caption cues when {tool('get_dataset_status')} reports a text index. "
        )
    else:
        text_tools = f"Use {tool('search_text')} for indexed document bodies and caption cues. "
    return (
        f"Start with {tool('get_overview')} for capabilities and {tool('get_dataset_status')} for release dates and coverage. "
        f"Use {tool('get_dataset_info')} relationship or recipe selectors for published joins and SQL examples. "
        'Search documents or entities, then follow published identifiers. '
        f"Use {tool('query_sql')} for arbitrary joins, nested lists and aggregations across all release tables. "
        'Document references and page cursors belong to one release. Saved file URLs are for you to fetch and read. '
        'Missing tables mean unavailable, not zero records. Witnesses identify appearances, not deduplicated people. '
        f"Use {tool('search_documents')} for metadata. {text_tools}"
        f"Read verified archived document text with {tool('get_document')}(section='text'); {tool('get_dataset_status')} describes index coverage. "
        f"Use {tool('get_hearing_bundle')} for a hearing dossier; {tool('get_transcript')} discovers release-bound official, committee and caption sources. "
        f"Pass a returned citation to {tool('resolve_citation')} to reopen its original passage."
    )


SERVER_INSTRUCTIONS_LOCAL_CONTRACT = PromptContract(
    name='server_instructions_local',
    title='Congress Explorer local server instructions',
    description='System instructions sent to MCP clients when archive document search is not configured.',
    args=(),
    tools=(
        'get_overview',
        'get_dataset_status',
        'get_dataset_info',
        'query_sql',
        'search_documents',
        'search_text',
        'get_document',
        'get_hearing_bundle',
        'get_transcript',
        'resolve_citation',
    ),
    profile='local',
    builder=lambda _args, tool: _server_instructions_text(tool, include_archive_search=False),
)

SERVER_INSTRUCTIONS_HOSTED_CONTRACT = PromptContract(
    name='server_instructions_hosted',
    title='Congress Explorer hosted server instructions',
    description='System instructions sent to MCP clients when SpicyEngine archive search is configured.',
    args=(),
    tools=(
        'get_overview',
        'get_dataset_status',
        'get_dataset_info',
        'query_sql',
        'search_documents',
        'search_docs',
        'read_section',
        'search_text',
        'get_document',
        'get_hearing_bundle',
        'get_transcript',
        'resolve_citation',
    ),
    profile='archive_search',
    builder=lambda _args, tool: _server_instructions_text(tool, include_archive_search=True),
)


def build_server_instructions(*, include_archive_search: bool = False) -> str:
    """Compile FastMCP server instructions through the declared PromptContract."""
    contract = SERVER_INSTRUCTIONS_HOSTED_CONTRACT if include_archive_search else SERVER_INSTRUCTIONS_LOCAL_CONTRACT
    allowed = MANIFEST_ALL_TOOLS if include_archive_search else MANIFEST_LOCAL_TOOLS
    return render_prompt(contract, {}, allowed_tools=allowed)


PROMPT_CONTRACTS: tuple[PromptContract, ...] = (
    PromptContract(
        name='research_bill_dossier',
        title='Research a bill dossier',
        description='Compile a bill record, chronological actions, floor roll calls, and archived documents for one bill_id.',
        args=(
            PromptArg(name='bill_id', description='Published bill identifier such as 119-hr-1.'),
        ),
        tools=('get_entity', 'get_bill_actions', 'get_roll_calls', 'search_documents'),
        profile='local',
        builder=lambda args, tool: (
            f"Research bill {args['bill_id']} in the selected release. "
            f"Call {tool('get_entity')} with table='bills' and id='{args['bill_id']}' for the published bill record, "
            f"then call {tool('get_bill_actions')} for chronological actions and {tool('get_roll_calls')} for recorded votes. "
            f"Use {tool('search_documents')} with measure_key='{args['bill_id']}' to find linked archived documents. "
            'Report the bill title, latest stage or public_law_number when present, action count, recorded vote totals, '
            'and document references without confusing unavailable detail tables with zero records.'
        ),
    ),
    PromptContract(
        name='inspect_hearing_dossier',
        title='Inspect a hearing dossier and transcripts',
        description='Gather a committee hearing dossier, discover official/committee/caption transcripts, and verify citations.',
        args=(
            PromptArg(name='event_id', description='Published meeting event_id such as 118001 or 335321.'),
        ),
        tools=('get_hearing_bundle', 'get_transcript', 'resolve_citation'),
        profile='local',
        builder=lambda args, tool: (
            f"Inspect congressional hearing event_id={args['event_id']}. "
            f"Start with {tool('get_hearing_bundle')} for event_id={args['event_id']} to inspect the meeting record, "
            'current witnesses, prepared testimony, transcripts, recordings, and published coverage. '
            f"Call {tool('get_transcript')} for event_id={args['event_id']} without source_id to inspect the source inventory "
            'and distinguish retained caption tracks (retained_track) from advertised_not_archived coverage. '
            f"When quoting an exact passage or cue returned by a read, verify it with {tool('resolve_citation')}."
        ),
    ),
    PromptContract(
        name='investigate_organization_testimony',
        title='Investigate an organization testimony dossier',
        description='Resolve a current or redirected organization ID and inspect its witness appearances and linked documents.',
        args=(
            PromptArg(name='org_id', description='Published current or retired organization identifier.'),
        ),
        tools=('run_research_query', 'get_entity', 'search_documents'),
        profile='local',
        builder=lambda args, tool: (
            f"Build an organization dossier for org_id='{args['org_id']}'. "
            f"Call {tool('run_research_query')} with name='organization_dossier' and org_id='{args['org_id']}' "
            'so 1-hop organization_redirects are followed and any redirected_from value is surfaced explicitly. '
            f"Cross-check canonical organization fields with {tool('get_entity')} (table='organizations') and locate "
            f"associated witness testimony through {tool('search_documents')} when needed. "
            'Report the canonical org_id, display_name, witness appearance count, and any coverage limits.'
        ),
    ),
    PromptContract(
        name='audit_document_accountability',
        title='Audit removed, retired, or recovered documents',
        description='Inspect release freshness and review removed, retired, recovered-only, or multi-edition archived records.',
        args=(
            PromptArg(
                name='churn_kind',
                description='Accountability subset: all, removed, retired, recovered, or multi_edition.',
                required=False,
                default='all',
            ),
        ),
        tools=('get_dataset_status', 'run_research_query', 'get_document'),
        profile='local',
        builder=lambda args, tool: (
            f"Audit archived document accountability for churn_kind='{args['churn_kind']}'. "
            f"First call {tool('get_dataset_status')} to record the selected release_id and publication coverage. "
            f"Then call {tool('run_research_query')} with name='accountability_documents' and churn_kind='{args['churn_kind']}' "
            'to inspect removed_on, hidden review removals, retired links, recovered-only copies, and multi-edition records. '
            f"For a returned document reference, call {tool('get_document')} to verify its provenance, sources, or recoveries."
        ),
    ),
    PromptContract(
        name='run_bill_documents_sql_recipe',
        title='Run the published bill_documents SQL recipe',
        description='Discover the published bill_documents recipe, execute it read-only, and verify a matched document.',
        args=(
            PromptArg(name='bill_id', description='Published bill identifier such as 119-hr-1.'),
        ),
        tools=('get_dataset_info', 'query_sql', 'get_document'),
        profile='local',
        builder=lambda args, tool: (
            f"Find documents annotated with bill {args['bill_id']} using the published SQL recipe. "
            f"Call {tool('get_dataset_info')} with recipe='bill_documents' to retrieve the release's parameterized SQL. "
            f"Execute that read-only SQL through {tool('query_sql')} with parameters=['{args['bill_id']}']. "
            f"Verify a matched link_key and release_id with {tool('get_document')} and report the filename and release_id."
        ),
    ),
    PromptContract(
        name='search_archived_passages',
        title='Search archived document passages via SpicyEngine',
        description='Check hosted SpicyEngine coverage, search archived document passages, and open exact cited pages.',
        args=(
            PromptArg(name='topic', description='Keywords or quoted phrase to search in archived documents.'),
        ),
        tools=('docs_health', 'search_docs', 'read_section'),
        profile='archive_search',
        builder=lambda args, tool: (
            f"Search archived congressional document passages for topic \"{args['topic']}\". "
            f"Call {tool('docs_health')} to verify search connectivity and indexed section coverage, "
            f"then call {tool('search_docs')} with query=\"{args['topic']}\". "
            f"Open returned hit URLs strictly through {tool('read_section')} without fabricating section paths."
        ),
    ),
)


def prompts_for_profile(*, include_archive_search: bool = False) -> tuple[PromptContract, ...]:
    """Return the PromptContracts active for the selected server profile."""
    if include_archive_search:
        return PROMPT_CONTRACTS
    return tuple(contract for contract in PROMPT_CONTRACTS if contract.profile == 'local')


def _format_prompt_docstring(contract: PromptContract) -> str:
    """Build a Google-style docstring so FastMCP publishes every PromptArg description on the wire."""
    if not contract.args:
        return contract.description
    arg_lines = '\n'.join(f'    {arg.name}: {arg.description}' for arg in contract.args)
    return f'{contract.description}\n\nArgs:\n{arg_lines}'


def _make_prompt_callable(
    contract: PromptContract,
    *,
    allowed_tools: AbstractSet[str] | None = None,
) -> Callable[..., str]:
    params = [
        inspect.Parameter(
            arg.name,
            inspect.Parameter.KEYWORD_ONLY,
            default=inspect.Parameter.empty if arg.required else ('' if arg.default is None else arg.default),
            annotation=str,
        )
        for arg in contract.args
    ]

    def handler(**kwargs: Any) -> str:
        return render_prompt(contract, kwargs, allowed_tools=allowed_tools)

    handler.__name__ = contract.name
    handler.__doc__ = _format_prompt_docstring(contract)
    handler.__signature__ = inspect.Signature(params, return_annotation=str)  # type: ignore[attr-defined]
    handler.__annotations__ = {arg.name: str for arg in contract.args} | {'return': str}
    return handler


def register_prompts(
    mcp: Any,
    *,
    include_archive_search: bool = False,
    allowed_tools: AbstractSet[str] | None = None,
) -> tuple[str, ...]:
    """Register every active PromptContract on a FastMCP server instance.

    Note on argument validation boundaries:
    - Direct ``render_prompt()`` calls enforce strict rejection of unknown argument keys.
    - At the MCP ``prompts/get`` wire boundary, pinned FastMCP ``FunctionPrompt`` filters
      unrecognized extra argument keys before invoking the handler while enforcing required
      and non-empty string checks inside ``render_prompt()``.
    """
    expected_tools = (
        allowed_tools
        if allowed_tools is not None
        else (MANIFEST_ALL_TOOLS if include_archive_search else MANIFEST_LOCAL_TOOLS)
    )
    registered: list[str] = []
    for contract in prompts_for_profile(include_archive_search=include_archive_search):
        unknown = sorted(set(contract.tools) - set(expected_tools))
        if unknown:
            raise ValueError(
                f'Prompt {contract.name!r} declares tool(s) not registered in this profile: {", ".join(unknown)}'
            )
        fn = _make_prompt_callable(contract, allowed_tools=expected_tools)
        mcp.prompt(name=contract.name, title=contract.title, description=contract.description)(fn)
        registered.append(contract.name)
    return tuple(registered)

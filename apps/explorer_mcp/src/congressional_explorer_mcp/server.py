"""The public MCP surface uses only the current published archive model."""
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
import math
from pathlib import Path
import time

import anyio
import httpx2 as httpx

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import StrictInt, StrictStr

from . import __version__
from .archive_data_search import register_data_search
from .archive_search import backend_origin, register_tools
from .models import (DocumentSearch, DocumentQuery, DocumentBatch, EntitySearch, EntityQuery,
                     SqlQuery, ExplorerError, MAX_BYTES, BillActions, RollCalls, MemberBallots,
                     ActivityQuery, ResearchQuery, SpicyEntityQuery, EntityRelationshipsQuery,
                     WitnessDisclosuresQuery)
from .spicyentities_bridge import get_spicy_entity_relationships, resolve_spicy_entity
from .witness_profiles_bridge import query_witness_disclosures, summarize_witness_profiles
from .prompt_contract import build_server_instructions, register_prompts
from .worker import Worker
from .release import PUBLICATION, encoded, load_selection, prepare
from .hearing_models import HearingBundleQuery, TranscriptQuery


def create_server(selection=None, *, timeout=10.0, search_timeout=35.0, data_dir=None, publication=PUBLICATION,
                  warm_on_start=False, search_origin=None, data_search_origin=None):
    if selection is None and data_dir is None:
        raise ValueError('A selected release or data directory is required')
    if (isinstance(search_timeout, bool) or not isinstance(search_timeout, (int, float))
            or not math.isfinite(search_timeout) or search_timeout <= 0):
        raise ValueError('Archive search timeout must be a positive number')
    worker = Worker(selection, timeout=timeout)
    setup_lock = anyio.Lock()
    origin = backend_origin(search_origin) if search_origin else None
    data_origin = backend_origin(data_search_origin) if data_search_origin else None
    profiles_cache_dir = (Path(data_dir) / 'witness_profiles_cache') if data_dir is not None else None
    spicyentities_cache_dir = (Path(data_dir) / 'spicyentities_cache') if data_dir is not None else None

    async def ensure_selection():
        if worker.selection is None:
            async with setup_lock:
                if worker.selection is None:
                    # Keep MCP initialization fast. The host may cancel a tool,
                    # but keep this lock until the preparer's thread finishes.
                    loader = partial(load_selection, data_dir) if (data_dir / 'selection.json').exists() else partial(prepare, data_dir, publication)
                    worker.selection = await anyio.to_thread.run_sync(loader)

    async def warm():
        await ensure_selection()
        return await worker.warm()

    @asynccontextmanager
    async def lifespan(server):
        try:
            if warm_on_start:
                await warm()
            async with AsyncExitStack() as stack:
                clients = {}
                if origin:
                    clients['archive_search'] = await stack.enter_async_context(
                        httpx.AsyncClient(base_url=origin, timeout=search_timeout, follow_redirects=False, trust_env=False))
                if data_origin:
                    clients['archive_data_search'] = await stack.enter_async_context(
                        httpx.AsyncClient(base_url=data_origin, timeout=search_timeout, follow_redirects=False, trust_env=False))
                yield clients
        finally:
            await worker.close()

    mcp = FastMCP(
        'Congress Explorer',
        version=__version__,
        lifespan=lifespan,
        instructions=build_server_instructions(include_archive_search=bool(origin)),
    )
    register_prompts(mcp, include_archive_search=bool(origin))

    async def selected_release():
        await ensure_selection()
        return worker.selection['release_id']

    prepared_page_link = register_tools(mcp, origin, selected_release, search_timeout) if origin else None
    if data_origin:
        register_data_search(mcp, selected_release, search_timeout)

    @mcp.custom_route('/ready', methods=['GET'])
    async def ready(request):
        """Open and warm the exact selected data and its index before reporting readiness."""
        from starlette.responses import JSONResponse
        try:
            result = await warm()
            return JSONResponse(dict(status='ready', version=__version__, release_id=result['release_id']),
                                headers={'Cache-Control': 'no-store'})
        except Exception:
            return JSONResponse(dict(status='unavailable'), status_code=503,
                                headers={'Cache-Control': 'no-store'})

    async def call(method, query):
        try:
            await ensure_selection()
            return await worker.call(method, query)
        except (ExplorerError, OSError, ValueError, KeyError, TypeError) as error:
            raise ToolError(str(error)) from error

    annotations = dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
        openWorldHint=selection is None)

    def bounded(result):
        if len(encoded(result))>MAX_BYTES:
            raise ExplorerError('Response exceeds 128 KiB; request fewer cues or a smaller max_chars window')
        return result

    def _merge_witness_profile_summaries(summaries, keys, *, include_items):
        matched = [summaries[k] for k in keys if k in summaries]
        if not matched:
            return None
        grants_count = 0
        fed_count = 0
        foreign_count = 0
        total_usd = 0.0
        top_funders = []
        grant_items = []
        grants_truncated = False
        career_count = 0
        claim_types = {}
        top_orgs = []
        career_items = []
        career_truncated = False
        release_id = None
        seen_grant_ids = set()
        seen_career_ids = set()
        for entry in matched:
            release_id = release_id or entry.get('release_id')
            gd = entry.get('grant_disclosures')
            if gd:
                grants_count += gd['count']
                fed_count += gd['federal_grant_contract_count']
                foreign_count += gd['foreign_gov_payment_count']
                total_usd += gd['total_disclosed_usd']
                for f in gd.get('top_funders', ()):
                    if f not in top_funders and len(top_funders) < 5:
                        top_funders.append(f)
                if gd.get('truncated'):
                    grants_truncated = True
                for item in gd.get('items', ()):
                    cid = item.get('claim_id')
                    if cid not in seen_grant_ids:
                        seen_grant_ids.add(cid)
                        grant_items.append(item)
            cc = entry.get('career_claims')
            if cc:
                career_count += cc['count']
                for k_ct, v_ct in cc.get('claim_types', {}).items():
                    claim_types[k_ct] = claim_types.get(k_ct, 0) + v_ct
                for org in cc.get('organizations', ()):
                    if org not in top_orgs and len(top_orgs) < 5:
                        top_orgs.append(org)
                if cc.get('truncated'):
                    career_truncated = True
                for item in cc.get('items', ()):
                    cid = item.get('claim_id')
                    if cid not in seen_career_ids:
                        seen_career_ids.add(cid)
                        career_items.append(item)
        out = {}
        if grants_count:
            gd_out = {
                'release_id': release_id,
                'count': grants_count,
                'federal_grant_contract_count': fed_count,
                'foreign_gov_payment_count': foreign_count,
                'total_disclosed_usd': round(total_usd, 2),
                'top_funders': top_funders,
            }
            if include_items:
                grant_items.sort(key=lambda x: (-(x.get('amount_usd') or -1.0), x.get('claim_id') or ''))
                gd_out['items'] = grant_items[:5]
                gd_out['truncated'] = grants_truncated or grants_count > len(gd_out['items'])
            out['grant_disclosures'] = gd_out
        if career_count:
            cc_out = {
                'release_id': release_id,
                'count': career_count,
                'claim_types': claim_types,
                'organizations': top_orgs,
            }
            if include_items:
                cc_out['items'] = career_items[:5]
                cc_out['truncated'] = career_truncated or career_count > len(cc_out['items'])
            out['career_claims'] = cc_out
        return out or None

    def _attach_row_profiles(result, row, merged, *, max_bytes=MAX_BYTES - 1024):
        if not merged:
            return
        added = []
        for field in ('grant_disclosures', 'career_claims'):
            if field in merged:
                row[field] = merged[field]
                added.append(field)
        if len(encoded(result)) <= max_bytes:
            return
        # Drop sample items first so counts and totals still fit inside the byte cap.
        for field in added:
            if 'items' in row[field]:
                row[field] = {k: v for k, v in row[field].items() if k != 'items'}
                row[field]['truncated'] = True
        if len(encoded(result)) <= max_bytes:
            return
        for field in added:
            row.pop(field, None)

    async def caption_read(target,query):
        if worker.selection['manifest'].get('text_index'):
            retained=await call('indexed_caption_text',dict(source=target,query=query.model_dump()))
            if retained is not None:
                return bounded(retained)
        from .caption_reader import read_caption_page
        async def resources(ordinal,limit):
            return await call('caption_resource_page',dict(source=target,ordinal=ordinal,limit=limit))
        return bounded(await read_caption_page(target,query,resources,data_dir=data_dir,timeout=timeout))

    async def transcript_read(query):
        inventory=await call('transcript_inventory',query.model_dump())
        if query.source_id is None:
            return inventory
        target=inventory['target']
        if target['kind']=='captions':
            return await caption_read(target,query)
        if query.cursor:
            raise ExplorerError('Document transcripts use page and character offset, not a caption cursor')
        document=DocumentQuery(**target['document_reference'],section='text',offset=query.offset,page=query.page,max_chars=query.max_chars,limit=query.limit)
        # A document reference, rather than the event, remains the owner of body identity.
        result=await read_document(document)
        result.update(event_id=query.event_id,source=target,state='available')
        return bounded(result)

    @mcp.tool(annotations=annotations)
    async def get_transcript(event_id: StrictStr | StrictInt, kind: str | None = None, source_id: str | None = None,
                             offset: StrictInt = 0,limit: StrictInt = 25,page: StrictInt | None = None,max_chars: StrictInt = 8000,
                             cursor: str | None = None,release_id: str | None = None) -> dict:
        """Discover and read official transcripts, committee transcripts, or timestamped captions by meeting.

        Without source_id, returns a source inventory; offset/limit page that inventory. Choose a returned
        source_id and release_id to read its exact source. Document sources use page and character offset/max_chars;
        captions use cue offset/limit and next_cursor for efficient continuation across retained playlist segments.
        A caption read without a cursor skips up to 256 segments that hold no cue (e.g. silence before a hearing
        opens) and names them in skipped_segments; next_cursor pages read at most 32 segments each.
        Caption timestamps retain their source timebase. Package context stays labelled and does not establish
        event-specific coverage. Missing resources and unsupported playlists are explicit; only archived bytes are fetched.
        The inventory's captions field (as on meeting records) explains an absent caption source.
        """
        try:
            query=TranscriptQuery(event_id=event_id,kind=kind,source_id=source_id,offset=offset,limit=limit,page=page,
                                  max_chars=max_chars,cursor=cursor,release_id=release_id)
            with anyio.fail_after(timeout):
                return await transcript_read(query)
        except TimeoutError as error:
            raise ToolError('Transcript read timed out') from error
        except (ExplorerError,OSError,ValueError,KeyError,TypeError) as error:
            raise ToolError(str(error)) from error

    @mcp.tool(annotations=annotations)
    async def get_hearing_bundle(event_id: StrictStr | StrictInt,include: list[str] | None = None,limit: StrictInt = 10,
                                 offsets: dict[str,StrictInt] | None = None,release_id: str | None = None) -> dict:
        """Return a bounded hearing dossier using published meeting, witness and recording associations.

        Includes meeting, committees, current witnesses, prepared_testimony, official_transcripts,
        committee_transcripts, captions, recordings and coverage. A sitting Member of Congress acting officially is
        listed among witnesses as witness_type member_appearance with matched_bioguide_id and match_basis; the
        witnesses coverage count holds only outside witnesses. Narrow include to those section names;
        each section's next request continues it using offsets. Transcript rows carry get_transcript references.
        Original recording observations and event versus package_context scope remain intact.
        The meeting row's captions {advertised, archived, basis} separates publisher-advertised captions
        (basis advertised_not_archived) from retained tracks get_transcript can read (retained_track).
        Empty sections mean unknown; unavailable tables remain distinct from zero observations.
        """
        value=dict(event_id=event_id,limit=limit,offsets=offsets or {},release_id=release_id)
        if include is not None:
            value['include']=include
        query=HearingBundleQuery.model_validate(value)
        result=await call('get_hearing_bundle',query.model_dump())
        witness_section=result.get('sections',{}).get('witnesses')
        witness_rows=witness_section.get('rows') if isinstance(witness_section,dict) else None
        if witness_rows:
            keys=[str(r.get('witness_key') or '').strip().lower() for r in witness_rows if r.get('witness_key')]
            if keys:
                summaries=await anyio.to_thread.run_sync(
                    partial(summarize_witness_profiles, keys, include_items=False, cache_dir=profiles_cache_dir)
                )
                if summaries:
                    for row in witness_rows:
                        wk=str(row.get('witness_key') or '').strip().lower()
                        if wk in summaries:
                            merged=_merge_witness_profile_summaries(summaries, [wk], include_items=False)
                            _attach_row_profiles(result, row, merged, max_bytes=MAX_BYTES - 2048)
        return result

    @mcp.tool(annotations=annotations)
    async def resolve_citation(citation: dict) -> dict:
        """Reopen an exact PDF/text passage, publisher-selected witness statement, or caption cue.

        Pass the citation returned by a text or cue read. Citations bind to one release, saved body,
        reading version and exact location; this tool reports unavailable or different_source instead of
        silently following a changed release or body. Witness attribution requires an exact published
        occurrence association; ambiguous names never establish ownership.
        """
        from .passage_reader import resolve_passage
        try:
            with anyio.fail_after(timeout):
                if len(encoded(citation))>16384:
                    raise ExplorerError('Citation exceeds the supported reference size')
                return bounded(await resolve_passage(citation,call,caption_read,data_dir=data_dir,timeout=timeout))
        except TimeoutError as error:
            raise ToolError('Citation read timed out') from error
        except (ExplorerError,OSError,ValueError,KeyError,TypeError) as error:
            raise ToolError(str(error)) from error

    @mcp.tool(annotations=annotations)
    async def get_overview() -> dict:
        """Read compact capabilities, table names, limits, and focused discovery selectors."""
        overview = await call('overview', {})
        if origin:
            overview['capabilities'].append('archive_document_search')
            overview['discovery']['archive_search'] = 'docs_health()'
        if data_origin:
            overview['capabilities'].append('archive_data_search')
            overview['discovery']['data_search'] = 'search_data(query)'
        return overview

    @mcp.tool(annotations=annotations)
    async def get_dataset_status() -> dict:
        """Read selected release/publication time, publisher update dates, observed coverage and gaps.

        Null dates are unavailable. Source updates, capture times, record dates and release publication are distinct.
        Bounds describe observed records and do not establish complete history. Reads retained metadata only.
        """
        status = await call('dataset_status', {})
        if origin:
            status['archive_document_search'] = dict(search='search_docs', read='read_section', coverage='docs_health')
        if data_origin:
            status['archive_data_search'] = dict(search='search_data', exact='query_sql', catalog='get_dataset_info')
        return status

    @mcp.tool(annotations=annotations)
    async def get_dataset_info(table: str | None = None, relationship: str | None = None, recipe: str | None = None) -> dict:
        """Discover tables, entity keys, coverage, and published relationship/recipe IDs.

        Pass one selector: table for columns, identity and incoming/outgoing IDs;
        relationship for keys and join meaning (also a pinned upstream relation's ID); recipe for parameterized DuckDB SQL.
        upstream_relations name SpicyRegs detail tables (actions, cosponsors, ballots, ...) by generation; tables available locally are listed separately; an upstream pin alone does not make rows queryable.
        Also accepts table=schema, capture_scope, or capture_profile for published controls.
        Recipe example parameters illustrate parameter format; substitute keys discovered via search_entities or search_documents.
        Examples are guidance, never executed by this tool. Older releases may lack relationship metadata.
        """
        return await call('dataset_info', dict(table=table, relationship=relationship, recipe=recipe))

    @mcp.tool(annotations=annotations)
    async def search_documents(query: DocumentSearch) -> dict:
        """Find documents by title/filename or exact published entity keys; returns references and saved file URLs.

        Text matches metadata, not full document text. Hidden documents are excluded by default.
        document_date is the document's own date; document_date_source says whether it came from the filename, content or the
        meeting date (null: no date). Where published, document_date_status 'suspect' marks a filename date that is far
        later than first capture or outside the document's Congress; treat it as a likely misreading, not the document's date.
        first_captured is when the archive first fetched it, and date_kind its basis
        (captured, import_day, unknown). Neither is a page-update date, and only a meeting-sourced date is the hearing date.
        measure_key and witness_key match direct list.<col>[] document annotations (list.measure_keys holds bill_ids);
        document_kind also matches the words the release's schema lists as the same kind (list.parquet synonyms,
        e.g. testimony and witness-statement).
        use the bill_hearing_transcripts, nomination_transcripts, and witness_transcripts recipes for package_id-linked hearing transcripts.
        sort='archive' preserves archive order. sort='recent' or 'oldest' uses accepted dates by default;
        include_suspect and include_undated opt into those rows. Older releases keep literal dates and report unavailable qualification.
        """
        return await call('search_documents', query.model_dump())

    async def read_document(query, *, body_budget=None, ctx=None):
        if query.section == 'text':
            indexed=await call('indexed_document_text',query.model_dump())
            if indexed is not None:
                return indexed
            from .body_reader import MAX_BODY_BYTES, read_document_body
            from .pdf_decoder import run_body_read
            target = await call('document_body_target', query.model_dump())
            if body_budget is not None:
                size = target.get('saved_bytes')
                charge = size if type(size) is int and size >= 0 else MAX_BODY_BYTES
                if charge > body_budget['remaining']:
                    raise ExplorerError('Batch body work budget reached; continue this item with get_document')
                body_budget['remaining'] -= charge
            try:
                with anyio.fail_after(timeout):
                    return await run_body_read(partial(read_document_body, target, query, data_dir=data_dir, timeout=timeout))
            except (TimeoutError, ExplorerError, OSError, ValueError, KeyError, TypeError) as error:
                message = 'Document body read timed out' if isinstance(error, TimeoutError) else str(error)
                if (ctx is not None and prepared_page_link and target['format'] == 'pdf'
                        and query.page is not None and not (query.offset or query.query or query.cursor)):
                    reference = target['reference']
                    try:
                        with anyio.move_on_after(min(timeout, 3.0)):
                            url = await prepared_page_link(ctx, reference['release_id'], reference['link_key'], query.page)
                            if url:
                                return dict(release_id=reference['release_id'], reference=reference, page=query.page,
                                            reading_state='prepared_page_available', reading_error=message,
                                            prepared_page_url=url)
                    except ToolError:
                        # Retain the original failure when no matching prepared page can be opened.
                        pass
                raise ToolError(message) from error
        return await call('get_document', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_document(query: DocumentQuery, ctx: Context) -> dict:
        """Read a document summary, paged sources or recoveries, publisher declarations, or body text.

        Use section='text' with optional page, offset, max_chars, or query (keyword/regex snippet search)
        to read verified PDF, HTML, XML, or plain-text document bodies from the archive.
        If a PDF page read from its start fails, a configured archive search service may supply a
        prepared_page_url that opens the exact page in a browser or via read_section. reading_error explains the original failure.
        Snippet matching uses a case-insensitive regex with a time limit. Invalid patterns are literal.
        Summary includes published_on and modified_on when supplied. They are publisher page dates.
        Use section='page_metadata' for paged declarations, including conflicting values and their source pointers.
        Use section='selected_text' with offset and max_chars for exact publisher-marked text and its citation.
        A recovery's kind states its relationship to the original, and identity_note adds an authored explanation when one
        was recorded (often null); a related file is not the original.
        """
        return await read_document(query, ctx=ctx)

    @mcp.tool(annotations=annotations)
    async def get_documents(query: DocumentBatch, ctx: Context) -> dict:
        """Read up to ten release-bound document requests in input order, with independent errors and paging.

        Each item has get_document's query shape, including section='summary' or 'text'. Successful result values
        equal single-document responses. next_query continues that item; deferred items retain their original query.
        Work is sequential, shares one request deadline and 64 MiB of declared archived body bytes (unknown sizes
        reserve 64 MiB). The aggregate response stays within 128 KiB. Retry budget-deferred items with get_document
        or a smaller batch. An item too large for the remaining budget is not partially returned.
        """
        from .body_reader import MAX_BODY_BYTES
        result = dict(release_id=None, items=[dict(status='deferred', next_query=item.model_dump(exclude_none=True),
            reason='Batch response or work budget reached; continue this item') for item in query.items])
        deadline = time.monotonic() + timeout
        body_budget = dict(remaining=MAX_BODY_BYTES)
        for index, item in enumerate(query.items):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                with anyio.fail_after(remaining):
                    value = await read_document(item, body_budget=body_budget, ctx=ctx)
                result['release_id'] = value.get('release_id') or result['release_id']
                entry = dict(status='ok', result=value)
                continuation = item.model_dump(exclude_none=True)
                if value.get('next_cursor'):
                    continuation['cursor'] = value['next_cursor']
                    entry['next_query'] = continuation
                elif value.get('next_offset') is not None:
                    continuation['offset'] = value['next_offset']
                    entry['next_query'] = continuation
                elif value.get('next_page') is not None:
                    continuation.update(page=value['next_page'], offset=0)
                    entry['next_query'] = continuation
            except TimeoutError:
                break
            except (ToolError, ExplorerError, OSError, ValueError, KeyError, TypeError) as error:
                entry = dict(status='error', error=str(error)[:2000], reference=dict(release_id=item.release_id, link_key=item.link_key))
                if 'work budget reached' in str(error):
                    continue
            previous = result['items'][index]
            result['items'][index] = entry
            if len(encoded(result)) > MAX_BYTES:
                result['items'][index] = previous
        if worker.selection is not None:
            result['release_id'] = worker.selection['release_id']
        return result

    @mcp.tool(annotations=annotations)
    async def search_entities(query: EntitySearch) -> dict:
        """Search any table the release's schema keys by a published identifier (get_dataset_info lists entity_keys).

        Text searches published names/titles/short_titles; filters are exact scalar field/value matches.
        rosters holds seat assignments (bioguide_id, system_code, role title); use the committee_roster recipe or members table for member names.
        Integer filters accept integers or base-10 integer strings; decimals, exponents and booleans are rejected.
        Use query_sql for dates, nested fields and multi-table joins.
        """
        return await call('search_entities', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_entity(query: EntityQuery) -> dict:
        """Read an entity by its published primary key, or page its directly associated documents.

        get_dataset_info lists entity_keys. Compound keys (rosters, meeting_coverage, ...) use search_entities.
        Default mode='detail' preserves all fields. mode='summary' reads scalar columns; fields selects exact published
        columns and always retains the primary key. get_dataset_info(table=...) lists available and summary fields.
        Omitted nested details remain available with mode='detail', fields, or query_sql list slicing.
        section='documents' follows direct list.<col>[] document annotations (list.measure_keys holds bill_ids);
        use nomination_transcripts, bill_hearing_transcripts, and witness_transcripts recipes for package_id-linked hearing transcripts.
        Integer IDs accept leading zeros and surrounding whitespace; decimals, exponents and booleans are rejected.
        Meeting records add captions: advertised (publisher video metadata or a recording says captions exist),
        archived (retained caption tracks) and basis (retained_track, advertised_not_archived, or the coverage reason).
        For a saved HLS (m3u8) track, saved_url downloads the retained playlist file.
        Relative segment paths refer to the publisher's playlist context. Use the publisher recording link for playback.
        """
        result = await call('get_entity', query.model_dump())
        if (query.section == 'record' and query.fields is None and query.mode == 'detail'
                and query.table in ('witnesses', 'people') and result.get('rows')):
            row = result['rows'][0]
            if query.table == 'witnesses':
                raw_keys = [row.get('witness_key')] if row.get('witness_key') else []
            else:
                raw_keys = list(row.get('witness_keys') or ())
            keys = [str(k).strip().lower() for k in raw_keys if str(k or '').strip()]
            if keys:
                summaries = await anyio.to_thread.run_sync(
                    partial(summarize_witness_profiles, keys, include_items=True, max_items=5, cache_dir=profiles_cache_dir)
                )
                if summaries:
                    merged = _merge_witness_profile_summaries(summaries, keys, include_items=True)
                    _attach_row_profiles(result, row, merged)
        return result

    @mcp.tool(annotations=annotations)
    async def query_sql(query: SqlQuery) -> dict:
        """Run one read-only DuckDB SELECT (WITH and FROM-first supported) with optional ? parameters.

        All published Parquet tables and the joined documents view are available. Nested types stay native.
        Use SELECT * EXCLUDE (facts) FROM documents when scanning document rows without provenance facts.
        Use hex(blob) for identifiers and unhex(?) for lookups. Fractional numbers return as strings to preserve precision.
        SQL compares system_code exactly. Codes are lowercase; a full committee usually ends 00 and its subcommittees
        share its first four letters (hsif00, hsif14), so match a committee family by prefix, e.g. LIKE 'hsif%'.
        committees.parent_system_code is authoritative where a task force's prefix differs from its parent's.
        Results have typed columns, a row/byte cap and a truncation flag; use SQL for further paging.
        Reads are limited to selected metadata files; network access, writes, extension loading and configuration changes are disabled.
        """
        return await call('query_sql', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_bill_actions(query: BillActions) -> dict:
        """Page every recorded bill action by calendar date and supplied local clock time, by bill or date window.

        since is inclusive and until exclusive (YYYY-MM-DD). Same-day source entries remain distinct by
        bill_id/action_index. Parseable local times sort first, then unknown times; no timezone is inferred.
        stage is an upstream derived status; voice actions remain actions, not ballots.
        Chamber follows source_system_name where explicit; source_generation/reference identify pinned rows.
        Missing detail tables return unavailable coverage, never a fabricated empty history.
        """
        return await call('get_bill_actions', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_roll_calls(query: RollCalls) -> dict:
        """Page full roll-call rows by vote_id, bill_id, chamber or inclusive/exclusive date window.

        Reads the entire selected roll-call input, including votes outside local bill/nomination profiles.
        Totals and individual ballots remain separate. bill_references retains source bill-action associations even outside local bill profiles.
        vote_day owns calendar filtering; vote_date preserves the publisher literal and its precision.
        """
        return await call('get_roll_calls', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_member_ballots(query: MemberBallots) -> dict:
        """Page individual ballots by vote_id, member_key or bioguide_id, with optional dated vote window.

        member_key preserves upstream member identity even where bioguide_id is unavailable.
        position and position_normalized stay distinct. Date filters join the roll call's vote_day;
        literal ballot vote_date is retained. Ballots are not vote totals or voice-vote actions.
        """
        return await call('get_member_ballots', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def get_activity(query: ActivityQuery) -> dict:
        """Read dated legislative events: bill actions, roll calls, nomination received/latest action, meeting schedules.

        since is inclusive, until exclusive; omitted until means onward. Dates have day precision and remain
        distinct by source occurrence key. Same-day actions follow supplied local clock time, then unknown times;
        no timezone is inferred. Committee resolves one published code/name and matches its exact
        associations. Topic resolves a published bill subject, including meetings explicitly linked to those bills. Roll calls follow direct
        bill_id and supported bill references without duplicating the vote.
        Coverage reports missing sources; schedules do not establish that a meeting occurred.
        """
        return await call('get_activity', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def run_research_query(query: ResearchQuery) -> dict:
        """Run recent_bills, pending_nominations, hearings_by_committee, legislation_by_subject, organization_dossier, or accountability_documents.

        Dates filter introduced, received or meeting_date, since inclusive/until exclusive; order is newest
        date then canonical ID. committee is one exact published code or unambiguous name; subject is one
        published subject label. organization_dossier resolves org_id (including 1-hop organization_redirects) with
        external IDs, witness breakdown, and linked documents. accountability_documents surfaces removed_on, hidden,
        retired_links (with/without successor_key), recovered-only (saved_kind='recovery'), and multi-edition records.
        Ambiguous input returns candidates. Pending means no terminal action recorded in a known latest action in
        this snapshot; missing latest actions remain unknown. Source references, missing fields and unavailable
        collection coverage are explicit. Continue with the returned cursor.
        """
        return await call('run_research_query', query.model_dump())

    @mcp.tool(annotations=annotations)
    async def resolve_entity(query: SpicyEntityQuery) -> dict:
        """Resolve a person, organization, agency, or hearing witness across federal registries via SpicyEntities.

        Pass system='name' to search canonical names, system='entity_id' for an opaque SpicyEntities ID
        (person:... or org:...), system='witness_key' for reviewed REF-085 witness-to-lobbyist verdicts,
        or any native scheme (bioguide, uei, cik, ein, fec_candidate, fec_committee, fr_agency,
        regulations_gov_agency, lda_lobbyist, lda_registrant, lda_client, wikidata, ror, lei, fjc).
        Set include_relationships=true to attach bounded publishable standing relationships alongside
        canonical identity, agency succession walks, cross-system IDs, and SpicyGov/CT links.
        """
        result = await anyio.to_thread.run_sync(
            partial(
                resolve_spicy_entity,
                system=query.system,
                identifier=query.identifier,
                entity_kind=query.entity_kind,
                include_relationships=query.include_relationships,
                limit=query.limit,
                cache_dir=spicyentities_cache_dir,
            )
        )
        return bounded(result)

    @mcp.tool(annotations=annotations)
    async def get_entity_relationships(query: EntityRelationshipsQuery) -> dict:
        """Read publishable SpicyEntities standing relationships (`projected_relationships.parquet`).

        Returns canonical witness-to-organization (`testified_representing`), revolving-door
        (`former_official_of`, `appointed_to`), committee (`committee_member`), campaign, and
        institutional (`ultimate_parent`, `connected_organization`, `officer_of`, `director_of`,
        `ten_percent_owner_of`) relationships with resolved canonical counterparty names.
        Pass either entity_id (a SpicyEntities `person:...`/`org:...` ID, or a CT witness_key,
        person_key, or org_id) or system + identifier (e.g. system='witness_key', 'bioguide',
        'sam', 'sec', 'fr_agency'). Strictly enforces publishable visibility and SHA-256 verification.
        """
        if not query.entity_id and not (query.system and query.identifier):
            raise ToolError('Provide either entity_id or both system and identifier')

        se_entity_id: str | None = None
        eff_system = query.system
        eff_identifier = query.identifier
        eff_kind = query.entity_kind
        archive_resolution: dict | None = None

        if query.entity_id:
            eid = query.entity_id.strip()
            if eid.startswith(('person:', 'org:')):
                se_entity_id = eid
            else:
                # Gracefully resolve CT archive witness_key, person_key, or org_id into a native scheme.
                for table_name in ('witnesses', 'people', 'organizations'):
                    try:
                        ent = await call('get_entity', {'table': table_name, 'id': eid, 'mode': 'detail'})
                    except ToolError:
                        continue
                    rows = ent.get('rows') or []
                    if not rows:
                        continue
                    row = rows[0]
                    if table_name == 'witnesses' and row.get('witness_key'):
                        eff_system = eff_system or 'witness_key'
                        eff_identifier = eff_identifier or str(row['witness_key']).strip().lower()
                        eff_kind = eff_kind or 'person'
                        archive_resolution = {'entity_id': eid, 'source': 'archive:witnesses', 'resolved_scheme': eff_system, 'resolved_identifier': eff_identifier}
                    elif table_name == 'people':
                        if row.get('bioguide_id'):
                            eff_system = eff_system or 'bioguide'
                            eff_identifier = eff_identifier or str(row['bioguide_id']).strip().upper()
                        else:
                            wkeys = [str(k).strip().lower() for k in (row.get('witness_keys') or ()) if str(k or '').strip()]
                            if wkeys:
                                eff_system = eff_system or 'witness_key'
                                eff_identifier = eff_identifier or wkeys[0]
                        eff_kind = eff_kind or 'person'
                        archive_resolution = {'entity_id': eid, 'source': 'archive:people', 'resolved_scheme': eff_system, 'resolved_identifier': eff_identifier}
                    elif table_name == 'organizations':
                        for ext in row.get('organization_ids') or ():
                            sc = str(ext.get('scheme') or '').strip()
                            val = str(ext.get('value') or '').strip()
                            if sc and val and sc.lower() != 'bag':
                                eff_system = eff_system or sc
                                eff_identifier = eff_identifier or val
                                break
                        eff_kind = eff_kind or 'organization'
                        archive_resolution = {'entity_id': eid, 'source': 'archive:organizations', 'resolved_scheme': eff_system, 'resolved_identifier': eff_identifier}
                    break
                if se_entity_id is None and not (eff_system and eff_identifier):
                    return {
                        'status': 'ok',
                        'available': True,
                        'audience': 'publishable',
                        'entity_ids': [],
                        'archive_resolution': archive_resolution or {'entity_id': eid, 'source': None},
                        'summary': {'total': 0, 'outgoing_count': 0, 'incoming_count': 0, 'by_relationship_type': {}},
                        'relationships': [],
                        'has_more': False,
                    }

        result = await anyio.to_thread.run_sync(
            partial(
                get_spicy_entity_relationships,
                entity_id=se_entity_id,
                system=eff_system,
                identifier=eff_identifier,
                entity_kind=eff_kind,
                relationship_type=query.relationship_type,
                direction=query.direction,
                current_only=query.current_only,
                limit=query.limit,
                offset=query.offset,
                cache_dir=spicyentities_cache_dir,
            )
        )
        if archive_resolution is not None:
            result['archive_resolution'] = archive_resolution
        while len(encoded(result)) > MAX_BYTES - 1024 and result.get('relationships'):
            result['relationships'].pop()
            result['has_more'] = True
        return bounded(result)

    @mcp.tool(annotations=annotations)
    async def get_witness_disclosures(query: WitnessDisclosuresQuery) -> dict:
        """Read verified public House Rule XI federal grants, foreign government payments, and career disclosures.

        Queries the published public witness-profiles dataset (audience='public', pii_audit.passed=true,
        SHA-256 verified) joined strictly by 16-hex witness_key (ct_witness_appearance) and optional
        deterministic spicyentities_org_id cross-links.
        Filter by witness_key, entity_id (a Congressional Tech person_key, org_id, or SpicyEntities
        person:/org: ID), free-text query, funder, recipient, disclosure_type ('federal_grant_contract'
        or 'foreign_gov_payment'), or claim_type ('employment', 'fiduciary', 'represented_entity',
        'education', 'military_rank', 'bar_admission', 'orcid'). Degrades gracefully when the live
        witness-profiles endpoint is unreachable.
        """
        resolved_keys: list[str] = []
        resolved_se_org_id: str | None = None
        entity_resolution: dict | None = None

        if query.witness_key:
            resolved_keys.append(query.witness_key.strip().lower())
            try:
                ent = await call('get_entity', {'table': 'witnesses', 'id': query.witness_key, 'mode': 'summary'})
                rows = ent.get('rows') or []
                if rows and rows[0].get('witness_key'):
                    canon = str(rows[0]['witness_key']).strip().lower()
                    if canon and canon not in resolved_keys:
                        resolved_keys.append(canon)
            except ToolError:
                pass

        if query.entity_id:
            eid = query.entity_id.strip()
            found_for_entity: list[str] = []
            source = None
            if eid.startswith('org:'):
                source = 'spicyentities'
                resolved_se_org_id = eid
                entity_resolution = {'entity_id': eid, 'source': source, 'spicyentities_org_id': eid}
            elif eid.startswith('person:'):
                source = 'spicyentities'
                resolved_se = await anyio.to_thread.run_sync(
                    partial(resolve_spicy_entity, system='entity_id', identifier=eid, limit=5)
                )
                for entity in resolved_se.get('entities') or ():
                    for ident in entity.get('identifiers') or ():
                        if ident.get('source_system') == 'ct_witness_appearance' and ident.get('source_identifier'):
                            found_for_entity.append(str(ident['source_identifier']).strip().lower())
                found_for_entity = list(dict.fromkeys(found_for_entity))
                entity_resolution = {'entity_id': eid, 'source': source, 'witness_keys': found_for_entity[:50]}
            else:
                for table_name in ('people', 'organizations', 'witnesses'):
                    try:
                        ent = await call('get_entity', {'table': table_name, 'id': eid, 'mode': 'detail'})
                    except ToolError:
                        continue
                    rows = ent.get('rows') or []
                    if not rows:
                        continue
                    row = rows[0]
                    source = f'archive:{table_name}'
                    if table_name == 'people':
                        found_for_entity.extend(
                            str(k).strip().lower() for k in (row.get('witness_keys') or ()) if str(k or '').strip()
                        )
                    elif table_name == 'organizations':
                        found_for_entity.extend(
                            str(a.get('witness_key')).strip().lower()
                            for a in (row.get('appearances') or ())
                            if a.get('witness_key')
                        )
                    elif table_name == 'witnesses' and row.get('witness_key'):
                        found_for_entity.append(str(row['witness_key']).strip().lower())
                    break
                found_for_entity = list(dict.fromkeys(found_for_entity))
                entity_resolution = {'entity_id': eid, 'source': source, 'witness_keys': found_for_entity[:50]}
            for wk in found_for_entity:
                if wk not in resolved_keys:
                    resolved_keys.append(wk)

        empty_key_match = bool(query.entity_id and not resolved_keys and not resolved_se_org_id)
        result = await anyio.to_thread.run_sync(
            partial(
                query_witness_disclosures,
                witness_keys=resolved_keys or None,
                spicyentities_org_id=resolved_se_org_id,
                query=query.query,
                funder=query.funder,
                recipient=query.recipient,
                disclosure_type=query.disclosure_type,
                claim_type=query.claim_type,
                include=query.include,
                limit=query.limit,
                offset=query.offset,
                empty_key_match=empty_key_match,
                cache_dir=profiles_cache_dir,
            )
        )
        if entity_resolution is not None:
            result['entity_resolution'] = entity_resolution
        # Trim tail items gracefully if large evidence quotes approach MAX_BYTES.
        while len(encoded(result)) > MAX_BYTES - 1024 and (result.get('career_claims') or result.get('grant_disclosures')):
            if len(result.get('career_claims', ())) >= len(result.get('grant_disclosures', ())):
                result['career_claims'].pop()
                result['career_claims_has_more'] = True
            else:
                result['grant_disclosures'].pop()
                result['grant_disclosures_has_more'] = True
        return bounded(result)

    return mcp

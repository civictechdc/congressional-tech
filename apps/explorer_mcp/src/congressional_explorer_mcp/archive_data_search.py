"""Release-bound semantic discovery for the published Parquet catalog."""
import json
from typing import Annotated, Literal

import anyio
from fastmcp import Context
from fastmcp.exceptions import ToolError
import httpx2 as httpx
from pydantic import Field

from .models import MAX_BYTES


def register_data_search(server, selected_release, timeout):
    @server.tool(annotations=dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))
    async def search_data(
        query: Annotated[str, Field(min_length=1, max_length=1000)],
        ctx: Context,
        table: Annotated[str, Field(pattern='^[a-z][a-z0-9_]*$', max_length=64)] | None = None,
        limit: Annotated[int, Field(strict=True, ge=1, le=25)] = 10,
        mode: Literal['semantic', 'keyword', 'hybrid'] = 'hybrid',
    ) -> dict:
        """Find Parquet datasets and records by meaning using BGE Small.

        A dataset hit has relationship and recipe IDs for get_dataset_info, and
        record hits include published keys for get_entity or query_sql. Use
        query_sql for full joins and counts, and search_docs for document passages.
        """
        release = await selected_release()
        body = dict(query=query, table=table, limit=limit, mode=mode, release_id=release)
        try:
            with anyio.fail_after(timeout):
                async with ctx.lifespan_context['archive_data_search'].stream('POST', '/v1/search-data', json=body) as response:
                    if response.status_code == 409:
                        raise ToolError('Data search is serving a different archive release.')
                    if response.status_code == 400:
                        raise ToolError('Data search rejected the query or table.')
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > MAX_BYTES:
                            raise ToolError('Data search response is too large. Request fewer results.')
                        data.extend(chunk)
            result = json.loads(data)
        except (httpx.HTTPError, TimeoutError, UnicodeError, ValueError) as error:
            raise ToolError('Archive data search is unavailable. Retry shortly.') from error
        if not isinstance(result, dict) or result.get('release_id') != release:
            raise ToolError('Data search is serving a different archive release.')
        return result

"""Send the Worker parity cases through the hosted FastMCP profile and real DuckDB reader."""
from base64 import b64encode
from hashlib import md5, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from congressional_explorer_mcp import api_surface
from congressional_explorer_mcp.release import encoded, prepare


def make_release(root):
    import duckdb

    entities = {
        'members': {'bioguide_id': 'P000197', 'name': 'Sample Member'},
        'meetings': {'event_id': 118001, 'title': 'Example meeting'},
        'bills': {'bill_id': '118-hr-1', 'sponsor_bioguide_id': 'P000197', 'title': 'Example bill'},
    }
    schema = {
        'schema_version': 1,
        'files': [{
            'name': f'{table}.parquet',
            'columns': [{'name': column, 'type': 'int64' if column == 'event_id' else 'string'}
                        for column in reversed(row)],
            'identity': {'kind': 'primary_key', 'scope': 'published identifier', 'fields': [next(iter(row))]},
        } for table, row in entities.items()],
        'relationships_version': 1,
        'relationships': [{
            'id': 'roster_member',
            'source': {'table': 'rosters', 'fields': ['bioguide_id']},
            'target': {'table': 'members', 'fields': ['bioguide_id']},
            'meaning': 'Member assigned to a committee seat.',
        }],
        'recipes': [{'id': 'member_ids', 'requires': ['members'], 'sql': 'SELECT bioguide_id FROM members'}],
    }
    (root / 'schema.json').write_bytes(encoded(schema))
    (root / 'capture_scope.json').write_bytes(encoded({'scope': 'Published records only'}))
    with duckdb.connect() as db:
        for table in ('list', 'detail', 'links', 'urls', 'sources', 'recoveries', 'url_state'):
            db.sql(f'SELECT 1 AS {table}_id').write_parquet(str(root / f'{table}.parquet'))
        for table, row in entities.items():
            fields = ', '.join('?::BIGINT AS event_id' if column == 'event_id' else f'? AS {column}' for column in row)
            # Exercise the two-range footer path and a different physical column order.
            metadata = ", KV_METADATA {padding: repeat('a', 9000)}" if table == 'bills' else ''
            db.execute(f'COPY (SELECT {fields}) TO ? (FORMAT PARQUET{metadata})',
                       [*row.values(), str(root / f'{table}.parquet')])

    files = []
    for path in sorted(root.iterdir()):
        data = path.read_bytes()
        files.append(dict(name=path.name, sha256=sha256(data).hexdigest(), md5=md5(data, usedforsecurity=False).hexdigest(),
                          size=len(data), rows=int(path.suffix == '.parquet')))
    identity = [1, [[f[k] for k in ('name', 'sha256', 'size', 'rows')] for f in files]]
    manifest = root / 'manifest.json'
    manifest.write_bytes(encoded(dict(schema_version=1, release_id=sha256(encoded(identity)).hexdigest(), files=files)))
    return prepare(root / 'selection', manifest), entities


def reference(root):
    # The spawned query worker imports this module too. Only the HTTP host needs FastMCP.
    from starlette.testclient import TestClient
    from congressional_explorer_mcp.server import create_server

    routes = api_surface.extract_gateway_http_routes()
    assert api_surface.diff_http_routes(routes).ok
    selection, entities = make_release(root)
    server = create_server(selection, search_origin='https://search.example')
    app = server.http_app(path='/mcp', stateless_http=True, json_response=True)
    examples = []
    with TestClient(app) as client:
        for request_id, name, args in [
            (0, 'get_overview', {}),
            ('modern', 'get_overview', {}),
            ('scope', 'get_dataset_info', {'table': 'capture_scope'}),
            ('relationship', 'get_dataset_info', {'relationship': 'roster_member'}),
            ('recipe', 'get_dataset_info', {'recipe': 'member_ids'}),
            ('meeting', 'get_entity', {'query': {'table': 'meetings', 'id': '00118001', 'fields': ['event_id']}}),
            ('member', 'get_entity', {'query': {'table': 'members', 'id': 'P000197', 'fields': ['bioguide_id']}}),
            ('bill', 'get_entity', {'query': {'table': 'bills', 'id': '118-hr-1', 'fields': ['bill_id']}}),
        ]:
            request = dict(jsonrpc='2.0', id=request_id, method='tools/call', params=dict(name=name, arguments=args))
            headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json',
                       'Mcp-Protocol-Version': '2025-06-18'}
            if request_id == 0:
                request['params']['_meta'] = {'progressToken': 0}
            if request_id == 'modern':
                headers.update({'Mcp-Protocol-Version': '2026-07-28', 'Mcp-Method': 'tools/call', 'Mcp-Name': name})
                request['params']['_meta'] = {
                    'progressToken': request_id,
                    'io.modelcontextprotocol/protocolVersion': headers['Mcp-Protocol-Version'],
                    'io.modelcontextprotocol/clientCapabilities': {},
                    'io.modelcontextprotocol/clientInfo': {'name': 'FastMCP', 'version': '4.1.4'},
                    'io.modelcontextprotocol/logLevel': 'debug',
                }
            response = client.post('/mcp', json=request, headers=headers)
            assert response.status_code == 200 and 'Mcp-Session-Id' not in response.headers, response.text
            payload = response.json()
            assert payload['result']['isError'] is False, payload
            examples.append(dict(request=request, response=payload, headers=headers))
    files = {p.name: b64encode(p.read_bytes()).decode() for p in root.iterdir() if p.is_file()}
    return dict(releaseId=selection['release_id'], files=files, entities=entities, examples=examples)


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        print(json.dumps(reference(Path(folder))))

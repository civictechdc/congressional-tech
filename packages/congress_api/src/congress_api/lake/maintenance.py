"""Application-owned lake rebuilds; native jobs move, compare and purge rows.

No generation is selected here. The caller can select the returned immutable
pin after equality succeeds, and separately supplies all kept input records
before requesting a purge. Raw objects are never inputs to a deletion.
"""
import gzip
import json
from math import isfinite
from pathlib import Path
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

from congress_api.lake.tables import (
    _identifier, _job, append_rows, create_table, table_input, validate_catalog_authority,
)
from congress_api.retention.provenance import file_pin, parquet_output, run_job


METRICS=('file_count','manifest_count','scan_planning_seconds')
PIN_FIELDS={'kind','metadata_location','table_uuid','snapshot','schema_id'}
METADATA_BYTES=64<<20
_MISSING=object()


def maintenance_decision(observations,thresholds):
    """Return exceeded metrics using a policy supplied from real measurements.

    Counts must be integers; elapsed seconds can be fractional. Equality does
    not cross a threshold. No production policy values are supplied by code.
    """
    for values in (observations,thresholds):
        if not isinstance(values,dict) or set(values)!=set(METRICS):
            raise ValueError('Maintenance needs all three explicit measured metrics')
        for metric,value in values.items():
            if (isinstance(value,bool) or not isinstance(value,(int,float))
                    or (isinstance(value,float) and not isfinite(value)) or value<0
                    or (metric!='scan_planning_seconds' and not isinstance(value,int))):
                raise ValueError('Maintenance metrics must be nonnegative finite numbers')
    return [metric for metric in METRICS if observations[metric]>thresholds[metric]]


def _pin(pin,name):
    if (not isinstance(pin,dict) or set(pin)!=PIN_FIELDS or pin['kind']!='native_table'
            or not isinstance(pin['metadata_location'],str) or not pin['metadata_location']
            or not isinstance(pin['schema_id'],int) or isinstance(pin['schema_id'],bool)
            or pin['schema_id']<0 or (pin['snapshot'] is not None and
                (not isinstance(pin['snapshot'],int) or isinstance(pin['snapshot'],bool)))):
        raise ValueError('Maintenance requires an exact native_table pin')
    try:table_uuid=str(UUID(pin['table_uuid']))
    except (ValueError,TypeError,AttributeError):
        raise ValueError('Maintenance requires a native table UUID') from None
    return dict(pin,name=name,table_uuid=table_uuid)


def _generation(pin,name):
    """A native pin, or a Parquet file held to its digest, as one named input."""
    if isinstance(pin,dict) and pin.get('kind')=='parquet':
        if set(pin)!={'kind','path','sha256','size'}:
            raise ValueError('Maintenance requires an exact Parquet pin')
        if file_pin(pin['path'])!={'sha256':pin['sha256'],'size':pin['size']}:
            raise ValueError('Maintenance Parquet generation does not match its pin')
        return table_input(name,pin['path'])
    return _pin(pin,name)


UTC_NAMES={'UTC','Etc/UTC','+00:00'}


def _loose(kind):
    """Drop nullability and spell UTC one way; Iceberg timestamptz stores no zone name."""
    if pa.types.is_list(kind):return pa.list_(pa.field(kind.value_field.name,_loose(kind.value_type)))
    if pa.types.is_struct(kind):return pa.struct([pa.field(f.name,_loose(f.type)) for f in kind])
    if pa.types.is_timestamp(kind) and kind.tz in UTC_NAMES:return pa.timestamp(kind.unit,tz='+00:00')
    return kind


def _schema(path,exact):
    schema=pq.read_schema(path)
    return schema if exact else pa.schema([pa.field(f.name,_loose(f.type)) for f in schema])


def _keys(keys):
    if not keys or isinstance(keys,str) or len(set(keys))!=len(keys):
        raise ValueError('Maintenance requires explicit unique primary key fields')
    return [_identifier(key) for key in keys]


def _query(work,engine,*,inputs,queries=(),outputs=()):
    work=Path(work).resolve()
    work.mkdir(parents=True,exist_ok=False)
    return run_job(work,engine,inputs=inputs,steps=[],outputs=list(outputs),queries=queries)


def _pk_query(name,quoted):
    fields=','.join(quoted)
    nulls=' OR '.join(field+' IS NULL' for field in quoted)
    return dict(name=name+'_pk',sql=f'''SELECT count(*) AS invalid FROM (
        SELECT {fields} FROM {name} GROUP BY {fields}
        HAVING count(*)>1 OR {nulls}) invalid_keys''')


def _check_primary_keys(reports):
    if any(rows[0]['invalid'] for name,rows in reports.items() if name.endswith('_pk')):
        raise ValueError('Maintenance refused an invalid primary key')


def _json_column_sql(col_sql,dtype):
    """Project any Arrow column to a canonical JSON-compatible DataFusion SQL expression."""
    if pa.types.is_binary(dtype) or pa.types.is_large_binary(dtype) or pa.types.is_fixed_size_binary(dtype):
        return f"encode(cast({col_sql} AS BYTEA),'hex')"
    if pa.types.is_timestamp(dtype) or pa.types.is_date(dtype):
        return f'cast({col_sql} AS BIGINT)'
    if pa.types.is_floating(dtype) or pa.types.is_decimal(dtype) or pa.types.is_null(dtype):
        return f'cast({col_sql} AS VARCHAR)'
    return col_sql


def _hex15_u64_sql(col,start):
    """Decode 15 lowercase hex chars starting at 1-based ``start`` into a 60-bit UBIGINT."""
    terms=[
        f"((strpos('0123456789abcdef',substr({col},{start+i},1))-1)::BIGINT<<{(14-i)*4})"
        for i in range(15)
    ]
    return 'cast(('+'|'.join(terms)+') AS BIGINT UNSIGNED)'


def row_hash_query(relation,schema,keys,*,query_name='row_hash',where=None,from_sql=None):
    """Single-pass order-independent row-hash + PK aggregate SQL for DataFusion (docspec-rs).

    Computes ``COUNT(*)``, NULL-PK count, ``COUNT(DISTINCT pk)``, and two 60-bit halves
    (120 bits total) of each row's canonical MD5 hash aggregated via ``BIT_XOR`` (unsigned
    64-bit) and exact 128-bit ``DECIMAL(38, 0)`` ``SUM`` (never floating-point ``DOUBLE``).
    """
    quoted=[_identifier(k) for k in keys]
    nulls=' OR '.join(f'{q} IS NULL' for q in quoted)
    pk_exprs=','.join(_json_column_sql(_identifier(k),schema.field(k).type) for k in keys)
    row_exprs=','.join(_json_column_sql(_identifier(f.name),f.type) for f in schema)
    source_sql=from_sql if from_sql is not None else relation
    where_clause=f' WHERE {where}' if where else ''
    h1=_hex15_u64_sql('h',1)
    h2=_hex15_u64_sql('h',16)
    sql=f'''SELECT
        count(*) AS row_count,
        count(*) FILTER (WHERE {nulls}) AS null_pk,
        count(DISTINCT pk_key) AS distinct_pk,
        cast(coalesce(bit_xor(h1),cast(0 AS BIGINT UNSIGNED)) AS VARCHAR) AS xor1,
        cast(coalesce(sum(cast(h1 AS DECIMAL(38,0))),0) AS VARCHAR) AS sum1,
        cast(coalesce(bit_xor(h2),cast(0 AS BIGINT UNSIGNED)) AS VARCHAR) AS xor2,
        cast(coalesce(sum(cast(h2 AS DECIMAL(38,0))),0) AS VARCHAR) AS sum2
    FROM (
        SELECT pk_key,{h1} AS h1,{h2} AS h2,{','.join(quoted)}
        FROM (
            SELECT {','.join(quoted)},json_array({pk_exprs}) AS pk_key,
                   md5(json_array({row_exprs})) AS h
            FROM {source_sql}{where_clause}
        ) hashed
    ) agg'''
    return dict(name=query_name,sql=sql)


def normalize_row_hash(row):
    """Normalize a single-pass row_hash_query result row into comparable scalar fields."""
    return dict(
        row_count=int(row['row_count']),
        null_pk=int(row['null_pk']),
        distinct_pk=int(row['distinct_pk']),
        xor1=str(row['xor1']),
        sum1=str(row['sum1']),
        xor2=str(row['xor2']),
        sum2=str(row['sum2']),
    )


def _check_row_hash_pk(agg):
    if agg['null_pk'] or agg['distinct_pk']!=agg['row_count']:
        raise ValueError('Maintenance refused an invalid primary key')


def read_iceberg_snapshots(metadata_location,*,metadata_bytes=None):
    """Read Iceberg snapshot summaries from a local metadata file (or supplied bytes), else None."""
    raw=metadata_bytes
    if raw is None:
        if not isinstance(metadata_location,str) or metadata_location.startswith('s3://'):
            return None
        path=Path(metadata_location.removeprefix('file://'))
        if not path.is_file():
            return None
        if path.stat().st_size>METADATA_BYTES:
            raise ValueError('Table metadata exceeds its size bound')
        raw=path.read_bytes()
    if raw[:2]==b'\x1f\x8b':
        raw=gzip.decompress(raw)
    if len(raw)>METADATA_BYTES:
        raise ValueError('Table metadata exceeds its size bound')
    doc=json.loads(raw)
    snapshots={}
    for snap in doc.get('snapshots') or ():
        if isinstance(snap,dict) and 'snapshot-id' in snap:
            snapshots[snap['snapshot-id']]=dict(
                parent=snap.get('parent-snapshot-id'),
                summary=dict(snap.get('summary') or {}),
            )
    return snapshots


def _verify_native_snapshot(pin,*,expected_total=None,expected_added=None,expected_parent=_MISSING,
                            expected_operation='append',metadata_bytes=None):
    """Validate Iceberg snapshot lineage and added-records/total-records manifest counts when available."""
    if not isinstance(pin,dict) or pin.get('kind')!='native_table':
        return None
    snap_id=pin.get('snapshot')
    if snap_id is None:
        if expected_total is not None and expected_total!=0:
            raise ValueError('Maintenance generations differ in typed rows')
        return None
    snapshots=read_iceberg_snapshots(pin.get('metadata_location'),metadata_bytes=metadata_bytes)
    if snapshots is None:
        return None
    if snap_id not in snapshots:
        raise ValueError('Maintenance snapshot is absent from Iceberg metadata')
    entry=snapshots[snap_id]
    summary=entry['summary']
    if expected_operation is not None and summary.get('operation')!=expected_operation:
        raise ValueError(f"Maintenance snapshot operation {summary.get('operation')!r} != {expected_operation!r}")
    if expected_parent is not _MISSING and entry['parent']!=expected_parent:
        raise ValueError('Maintenance snapshot lineage does not match expected parent snapshot')
    if expected_added is not None and 'added-records' in summary:
        if int(summary['added-records'])!=expected_added:
            raise ValueError('Maintenance snapshot added-records differs from expected row count')
    if expected_total is not None and 'total-records' in summary:
        if int(summary['total-records'])!=expected_total:
            raise ValueError('Maintenance snapshot total-records differs from expected row count')
    if expected_operation=='append':
        for field in ('deleted-records','added-delete-files','added-position-deletes','added-equality-deletes'):
            if field in summary and int(summary[field])!=0:
                raise ValueError(f'Maintenance append snapshot unexpectedly recorded {field}')
    return entry


def verify_generations(old_pin,new_pin,*,keys,engine,work,exact=True,deep_verify=False,
                       precomputed_old=None,expected_added=None,expected_parent=_MISSING):
    """Refuse unequal typed rows or invalid keys across two generations.

    By default (``deep_verify=False``), checks exact/loose typed Arrow schemas (0-row
    metadata query), Iceberg snapshot lineage + ``added-records``/``total-records`` when
    accessible, and a single-pass order-independent row-hash + PK aggregate per side
    (``COUNT(*)``, NULL/unique PK check, 120-bit ``BIT_XOR`` + exact ``DECIMAL(38,0)``
    ``SUM``). Pass ``deep_verify=True`` for an explicit full bidirectional ``EXCEPT ALL``
    audit. Either side may be a pinned Parquet file.
    """
    quoted=_keys(keys)
    work=Path(work).resolve()
    if deep_verify or precomputed_old is None:
        inputs=[_generation(old_pin,'old_rows'),_generation(new_pin,'new_rows')]
        schemas=work/'schemas'
        _query(schemas,engine,inputs=inputs,outputs=[
            parquet_output(schemas,name,f'SELECT * FROM {name} WHERE FALSE',keys)
            for name in ('old_rows','new_rows')])
        old_schema=_schema(schemas/'old_rows.parquet',exact)
        new_schema=_schema(schemas/'new_rows.parquet',exact)
        if not old_schema.equals(new_schema,check_metadata=False):
            raise ValueError('Maintenance generations differ in typed schema')
        if deep_verify:
            reports=_query(work/'compare',engine,inputs=inputs,queries=[
                _pk_query('old_rows',quoted),_pk_query('new_rows',quoted),
                # One direction per query, so only one unspillable hash build is live at a time.
                *(dict(name=name,sql=f'SELECT count(*) AS differences FROM (SELECT * FROM {left} EXCEPT ALL SELECT * FROM {right}) delta')
                  for name,left,right in (('old_only','old_rows','new_rows'),('new_only','new_rows','old_rows')))])
            _check_primary_keys(reports)
            if reports['old_only'][0]['differences'] or reports['new_only'][0]['differences']:
                raise ValueError('Maintenance generations differ in typed rows')
            return
        raw_schema=pq.read_schema(schemas/'new_rows.parquet')
        reports=_query(work/'compare',engine,inputs=inputs,queries=[
            row_hash_query('old_rows',raw_schema,keys,query_name='old_hash'),
            row_hash_query('new_rows',raw_schema,keys,query_name='new_hash'),
        ])
        old_agg=normalize_row_hash(reports['old_hash'][0])
        new_agg=normalize_row_hash(reports['new_hash'][0])
        _check_row_hash_pk(old_agg)
        _check_row_hash_pk(new_agg)
    else:
        new_input=_generation(new_pin,'new_rows')
        schemas=work/'schemas'
        _query(schemas,engine,inputs=[new_input],outputs=[
            parquet_output(schemas,'new_rows','SELECT * FROM new_rows WHERE FALSE',keys)])
        raw_schema=pq.read_schema(schemas/'new_rows.parquet')
        old_schema=precomputed_old['schema'] if exact else pa.schema(
            [pa.field(f.name,_loose(f.type)) for f in precomputed_old['schema']])
        new_schema=_schema(schemas/'new_rows.parquet',exact)
        if not old_schema.equals(new_schema,check_metadata=False):
            raise ValueError('Maintenance generations differ in typed schema')
        reports=_query(work/'compare',engine,inputs=[new_input],queries=[
            row_hash_query('new_rows',raw_schema,keys,query_name='new_hash'),
        ])
        old_agg=precomputed_old['agg']
        new_agg=normalize_row_hash(reports['new_hash'][0])
        _check_row_hash_pk(old_agg)
        _check_row_hash_pk(new_agg)
    if old_agg!=new_agg:
        raise ValueError('Maintenance generations differ in typed rows')
    _verify_native_snapshot(
        new_pin,
        expected_total=new_agg['row_count'],
        expected_added=expected_added,
        expected_parent=expected_parent,
        expected_operation='append' if expected_added is not None or expected_parent is not _MISSING else None,
    )


def rebuild_generation(old_pin,*,engine,work,catalog_root,table,schema,location,keys,definition,
                       deep_verify=False):
    """Build a fresh generation and return its pin only after native equality.

    The immutable source is exported once, ordered by its validated unique PK
    (O(N log N)); PK validity and single-pass row-hash aggregates are computed
    on the exported local Parquet (zero extra remote scans of ``old_pin``).
    A failure can leave an unselected candidate, never an automatically purged old generation.
    """
    validate_catalog_authority(engine,catalog_root)
    _keys(keys)
    old=_pin(old_pin,'old_rows')
    if not isinstance(definition,str) or not definition:
        raise ValueError('Maintenance requires an explicit source definition')
    fields={field['name']:field for field in schema['fields']}
    if (any(key not in fields or not fields[key]['required'] for key in keys)
            or set(schema.get('identifier-field-ids',[]))!={fields[key]['id'] for key in keys}):
        raise ValueError('Maintenance schema must declare its required primary key')
    work=Path(work).resolve()
    exported=work/'source'
    try:
        _query(exported,engine,inputs=[old],outputs=[
            parquet_output(exported,'rows','SELECT * FROM old_rows',keys)])
    except Exception as error:
        if 'ordering keys are not unique' in str(error) or 'ordering key' in str(error).lower():
            raise ValueError('Maintenance refused an invalid primary key') from error
        raise
    exported_path=exported/'rows.parquet'
    exported_schema=pq.read_schema(exported_path)
    reports=_query(work/'keys',engine,inputs=[table_input('old_rows',exported_path)],queries=[
        row_hash_query('old_rows',exported_schema,keys,query_name='old_hash')])
    old_agg=normalize_row_hash(reports['old_hash'][0])
    _check_row_hash_pk(old_agg)
    create_table(engine=engine,work=work/'create',catalog_root=catalog_root,
        table=table,schema=schema,location=location)
    result=append_rows(exported_path,engine=engine,work=work/'append',
        catalog_root=catalog_root,table=table,keys=keys,definition=definition)
    if isinstance(result.get('files'),list):
        if sum(int(entry['rows']) for entry in result['files'])!=old_agg['row_count']:
            raise ValueError('Maintenance rebuild appended row count differs from source')
    pin=dict(kind='native_table',snapshot=result.get('snapshot'),
        **{field:result[field] for field in PIN_FIELDS-{'kind','snapshot'}})
    verify_generations(
        old_pin,pin,keys=keys,engine=engine,work=work/'verify',
        deep_verify=deep_verify,
        precomputed_old=None if deep_verify else dict(schema=exported_schema,agg=old_agg),
        expected_added=old_agg['row_count'] if old_agg['row_count'] else None,
        expected_parent=None if pin['snapshot'] is not None else _MISSING,
    )
    return pin


def purge_generation(pin,*,table,kept_inputs,engine,work,catalog_root):
    """Purge only an exact unkept native generation, with native UUID/pin guards.

    Every supplied kept release input record is visited, including historical
    input identities of one release. O(P) over their metadata; no raw deletion.
    A UUID match also protects earlier snapshots of the same physical table.
    The caller must collect the full kept set under the maintenance/publish lock.
    """
    selected=_pin(pin,'selected')
    if not isinstance(kept_inputs,(list,tuple)):
        raise ValueError('Maintenance requires all kept release input records')
    def visit(value):
        if isinstance(value,dict):
            if 'metadata_location' in value or value.get('kind')=='native_table':
                kept=_pin({key:value[key] for key in PIN_FIELDS if key in value},'kept')
                if (kept['metadata_location']==selected['metadata_location']
                        or kept['table_uuid']==selected['table_uuid']):
                    raise ValueError('A kept release pins this native generation')
            for child in value.values():visit(child)
        elif isinstance(value,(list,tuple)):
            for child in value:visit(child)
    for record in kept_inputs:
        if not isinstance(record,dict):
            raise ValueError('Maintenance requires kept release input records')
        visit(record)
    return _job(engine,work,catalog_root=catalog_root,operations=[dict(kind='purge',
        name='purge',table=table,table_uuid=selected['table_uuid'],
        metadata_location=selected['metadata_location'])])

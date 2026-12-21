"""Preflight check ensuring prior House hearing and MODS sources stay selected (c3p-ffq0)."""
import pyarrow.parquet as pq


def require_prior_appearance_sources(prepared, *, engine):
    """Refuse a missing House hearing or MODS print before generating the archive (c3p-ffq0).

    The producer and its completeness check share a fetch predicate. A previously
    published body can fall outside both. Compare the ledger with the model's
    pinned selection, independently of capture eligibility. A possible replacement
    or a reviewed historical key still needs the normal identity and release checks.
    """
    from congress_api.retention.provenance import parquet_output, run_job

    if not prepared['include_entities']:
        return
    names = {'prior_witnesses', 'historical_witness_keys', 'parser_versions',
             'appearance_records', 'appearance_records_input'}
    inputs = [item for item in prepared['inputs'] if item['name'] in names]
    prior = next(item for item in inputs if item['name'] == 'prior_witnesses')
    if not pq.read_metadata(prior['path']).num_rows:
        return

    # Reuse the normal Parquet/native and in-memory selectors. Prefer the raw
    # pre-override selection when available so source coverage stays independent
    # of active suppress overrides and needs no appearance_overrides input.
    selected_name = (
        'selected_appearance_records_raw'
        if any(step['name'] == 'selected_appearance_records_raw' for step in prepared['prelude'])
        else 'selected_appearance_records'
    )
    steps = [dict(step, materialize=False) for step in prepared['prelude']
             if step['name'] in ('appearance_records_input', selected_name)]
    steps.append(dict(name='appearance_sources', materialize=True, sql=f"""
        SELECT source,record_sha_hex,event_id,nullif(trim(package_id),'') AS package_id
        FROM {selected_name}
        WHERE source IN ('house_xml','mods') AND status='completed' AND array_length(appearances)>0"""))
    gaps = """
        WITH prior AS (
            SELECT p.witness_key,p.person_key,p.source,p.event_id,p.package_id,p.source_locator,
                   lower(encode(p.record_sha,'hex')) AS record_sha
            FROM historical_witness_keys h
            RIGHT ANTI JOIN prior_witnesses p ON h.old_key=p.witness_key AND h.source=p.source
            WHERE p.witness_key IS NOT NULL AND p.source IN ('house_xml','mods')
        ), missing_body AS (
            SELECT p.* FROM appearance_sources s RIGHT ANTI JOIN prior p
            ON s.source=p.source AND s.record_sha_hex=p.record_sha
        ), missing_print AS (
            SELECT p.* FROM appearance_sources s RIGHT ANTI JOIN missing_body p
            ON s.source=p.source AND s.package_id=p.package_id
        )
        SELECT p.* FROM appearance_sources s RIGHT ANTI JOIN missing_print p
        ON s.source=p.source AND p.source='house_xml' AND s.event_id=p.event_id"""
    directory = prepared['evidence'] / 'prior-appearance-sources'
    output = parquet_output(directory, 'missing_sources', gaps, ['source', 'witness_key'])
    run_job(directory, engine, inputs=inputs, steps=steps, outputs=[output])
    count = pq.read_metadata(output['path']).num_rows
    if count:
        raise ValueError(f'{count} prior witness keys lack a selected source. '
                         f'Check retained records and parser versions in {output["path"]}')

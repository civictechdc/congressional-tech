"""Shared native release layout; application models supply complete document rows."""
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from hashlib import md5, sha256
from congress_shared.custody import write_atomic_bytes

from viewer_publication.archive_model_lifetimes import retire_relations
from viewer_publication.archive_parquet import write_release_parquet
from viewer_publication.meeting_detail_observations import UNKNOWN_OBSERVATION
from viewer_publication.lookup_aliases import ALIAS_PATTERN, ALIAS_PREFIX, serialization_alias_sql
import json
from pathlib import Path


ROOT = Path(__file__).parents[4]


EMPTY_STRINGS = "arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')"


def legacy_meeting_keys(url):
    """Retain the old catalog URL selector for conversion and parity checks."""
    key = 'coalesce(' + ','.join(f"array_element(regexp_match({url},'{pattern}'),1)" for pattern in [
        '/meetings/[^/]+/[^/]+/[0-9]{8}/([0-9]+)/', '(?i)[?&]eventid=([0-9]+)',
        '/(?:house|senate|joint)-event/([0-9]+)']) + ')'
    numeric = f'try_cast({key} AS BIGINT)'
    return f'CASE WHEN {numeric} IS NULL THEN {EMPTY_STRINGS} ELSE make_array(cast({numeric} AS VARCHAR)) END'


TS = "arrow_cast(NULL,'Timestamp(Microsecond, Some(\"UTC\"))')"


def _empty_struct(**fields):
    args = ','.join(f"'{name}',{value}" for name, value in fields.items())
    return f'array_slice(make_array(named_struct({args})),1,0)'


NULL_LAKE_MEETING_DOCUMENT_REFERENCES = 'CASE WHEN false THEN ' + _empty_struct(
    collection='cast(NULL AS VARCHAR)', ordinal='cast(NULL AS INT)', url='cast(NULL AS VARCHAR)',
    role='cast(NULL AS VARCHAR)', format='cast(NULL AS VARCHAR)', description='cast(NULL AS VARCHAR)',
    name='cast(NULL AS VARCHAR)') + ' END'


NULL_MEETING_DOCUMENT_REFERENCES = 'CASE WHEN false THEN ' + _empty_struct(
    collection='cast(NULL AS VARCHAR)', ordinal='cast(NULL AS INT)', url='cast(NULL AS VARCHAR)',
    role='cast(NULL AS VARCHAR)', format='cast(NULL AS VARCHAR)', description='cast(NULL AS VARCHAR)',
    name='cast(NULL AS VARCHAR)', listing_status='cast(NULL AS VARCHAR)',
    last_listed_on='cast(NULL AS DATE)', unlisted_since='cast(NULL AS DATE)',
    unlisted_by_record_sha='cast(NULL AS VARCHAR)') + ' END'


EMPTY_UNLISTED_SUBJECTS = _empty_struct(
    subject_key='cast(NULL AS VARCHAR)', last_listed_on='cast(NULL AS DATE)',
    unlisted_since='cast(NULL AS DATE)', unlisted_by_record_sha='cast(NULL AS VARCHAR)')


EMPTY_ALTERNATES = _empty_struct(format='cast(NULL AS VARCHAR)', body="arrow_cast(NULL,'FixedSizeBinary(32)')",
                                suffix='cast(NULL AS VARCHAR)', size='cast(NULL AS BIGINT)')


EMPTY_FACTS = _empty_struct(field='cast(NULL AS VARCHAR)', value='cast(NULL AS VARCHAR)')


EMPTY_PAGE_METADATA = _empty_struct(field='cast(NULL AS VARCHAR)', value='cast(NULL AS VARCHAR)', format='cast(NULL AS VARCHAR)',
    path='cast(NULL AS VARCHAR)', date='cast(NULL AS DATE)', precision='cast(NULL AS VARCHAR)', resolved='cast(NULL AS VARCHAR)',
    selected='cast(NULL AS BOOLEAN)', context_url='cast(NULL AS VARCHAR)')


# A document with no html reading has no main content: a NULL struct of the declared shape.
NO_MAIN_CONTENT = ("CASE WHEN false THEN named_struct('outcome',cast(NULL AS VARCHAR),'selector',cast(NULL AS VARCHAR),"
    "'text_sha256',cast(NULL AS VARCHAR),'text_bytes',cast(NULL AS INT),'snippet',cast(NULL AS VARCHAR),"
    "'reader_version',cast(NULL AS VARCHAR),'reading_status',cast(NULL AS VARCHAR),'reason',cast(NULL AS VARCHAR),"
    "'facts_limited',cast(NULL AS BOOLEAN),'text_available',cast(NULL AS BOOLEAN),'decision_id',cast(NULL AS VARCHAR),"
    "'evidence_limited',cast(NULL AS BOOLEAN)) END")


PAGE_DEFAULTS = dict(description='cast(NULL AS VARCHAR)', published_on='cast(NULL AS DATE)', modified_on='cast(NULL AS DATE)',
    publisher_labels="arrow_cast(array_slice(make_array(cast(NULL AS VARCHAR)),1,0),'List(Utf8)')",
    page_metadata=EMPTY_PAGE_METADATA, main_content=NO_MAIN_CONTENT, selected_text='cast(NULL AS VARCHAR)')


LIST_COLUMNS = ['filename', 'title', 'print_number', 'document_kind', 'document_family', 'committee_keys', 'chambers',
    'congress', 'format', 'document_date', 'document_date_status', 'first_captured', 'date_kind', 'saved_kind', 'hidden',
    'meeting_keys', 'measure_keys', 'bioguide_ids', 'witness_keys', 'version_keys']


# Declared page metadata (ct-93zs D5): detail only, selected by model SQL and page-signals.json.
PAGE_COLUMNS = ['description', 'published_on', 'modified_on', 'publisher_labels', 'page_metadata', 'main_content', 'selected_text']


DETAIL_COLUMNS = ['link_key', 'saved_body', 'saved_suffix', 'saved_media_type', 'saved_bytes',
    'document_date_source', 'title_source', 'in_archive_since', 'removed_on', 'review_note', 'review_decided_at',
    'src_start', 'src_len', 'rec_start', 'rec_len', 'alternates', 'package_id', 'facts', *PAGE_COLUMNS]


def document_as_of(value=None):
    """Take the UTC calendar day once, before any work on the release."""
    if value is None:
        return datetime.now(UTC).date()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError('A release timestamp must specify a timezone')
        return value.astimezone(UTC).date()
    if not isinstance(value, date):
        raise ValueError('Expected a release date')
    return value


def document_limits(as_of=None):
    """Use the same two-year horizon for dates and Congresses, including leap days."""
    day = document_as_of(as_of)
    last = day.replace(year=day.year + 2, day=min(day.day, monthrange(day.year + 2, day.month)[1]))
    congress = 1 + ((last - timedelta(days=2)).year - 1789) // 2
    return f"BETWEEN 74 AND {congress}", f"BETWEEN DATE '1789-03-04' AND DATE '{last.isoformat()}'"


def checked_congress(number, day, filename, limits):
    """Allow historical prints back to the inference floor. HHRG is a modern convention."""
    congress, dates = limits
    return f"""CASE WHEN {number} {congress} AND ({number}>=90 OR (
        NOT regexp_like(coalesce({filename},''),'(?i)(^|[.])hhrg-')
        AND ({day} IS NULL OR {day} NOT {dates}
             OR date_part('year',{day}) BETWEEN 2*{number}+1786 AND 2*{number}+1790)))
        THEN {number} END"""


def document_sql(name, *, root=ROOT, as_of):
    """Validate source candidates before ranking, aggregation and fallback selection."""
    limits = document_limits(as_of)
    congress, dates = limits
    sql = (Path(root) / 'model/sql' / (name + '.sql')).read_text()
    if '{{PACKAGE_CONGRESS}}' in sql:
        package = ('a.package_id' if name == 'document-recovery-normalized' else
                   'CASE WHEN NOT coalesce(pk.bill_package_conflict,false) AND NOT coalesce(bd.package_withheld,false) '
                   'THEN coalesce(pk.package_id,x.package_id) END')
        number = (f"try_cast((regexp_match(coalesce({package},''),"
                  "'(?i)^(?:CHRG|CRPT|CPRT|CDOC|BILLS)-([1-9][0-9]{0,2})'))[1] AS INT)")
        sql = sql.replace('{{PACKAGE_CONGRESS}}', f'CASE WHEN {number} {congress} THEN {number} END')
    return (sql.replace('{{DATE_LIMIT}}', dates)
            .replace('{{READING_CONGRESS}}', checked_congress('f.congress', 'f.filename_date', 'f.congress_name', limits))
            .replace('{{LINK_CONGRESS}}', checked_congress('a.congress', 'a.filename_date', 'f.filename', limits))
            .replace('{{COPY_CONGRESS}}', checked_congress('x.congress', 'x.filename_date', 'x.filename', limits))
            .replace('{{SAVED_CONGRESS}}', checked_congress('fc.congress', 'fc.filename_date', 's.filename', limits))
            .replace('{{MEETING_CONGRESS}}', checked_congress('ml.congress', 'ml.meeting_date', 'NULL', limits)))


def document_filename_sql(root=ROOT, *, as_of=None):
    return document_sql('document-filename-facts', root=root, as_of=as_of)


# A filename date is suspect when it is more than 30 days after the archive's first capture
# (committees post hearing documents ahead of the hearing date), or its year falls outside the
# tagged Congress's two years with one year of margin (Congress n begins in 1789+2(n-1)).
# This status applies only after removing out-of-range dates from every source.
DOCUMENT_DATE_STATUS = """CASE WHEN document_date IS NULL THEN NULL
    WHEN document_date_source='filename' AND (document_date>first_captured+INTERVAL '30 days' OR (congress IS NOT NULL AND (
        date_part('year',document_date)<1789+2*(cast(congress AS INT)-1)-1
        OR date_part('year',document_date)>1789+2*(cast(congress AS INT)-1)+3)))
    THEN 'suspect' ELSE 'accepted' END"""


# The keyed document table: detail-only columns, then the list projection. A new
# document field needs one entry in a constant above; detail carries it from there.
DOCUMENT_COLUMNS = [*DETAIL_COLUMNS, *LIST_COLUMNS]


LIST_DICTIONARY = [*(f'{name}.list.item' for name in ['document_kind', 'document_family', 'committee_keys', 'chambers', 'meeting_keys', 'measure_keys', 'bioguide_ids', 'witness_keys', 'version_keys']), 'format', 'document_date_status', 'date_kind', 'saved_kind']


DETAIL_DICTIONARY = ['saved_suffix', 'saved_media_type', 'document_date_source', 'title_source', 'alternates.list.item.format', 'alternates.list.item.suffix', 'facts.list.item.field',
    'publisher_labels.list.item', 'page_metadata.list.item.field', 'page_metadata.list.item.format', 'page_metadata.list.item.precision', 'main_content.outcome']


MEETING_DICTIONARY = ['chamber', 'meeting_type', 'status', 'congress_gov_meeting_type', 'access', 'access_basis', 'rescheduled_basis', 'committees.list.item.system_code', 'committees.list.item.role', 'subject_keys.list.item', 'transcripts.list.item.source', 'transcripts.list.item.language', 'transcripts.list.item.production']


def _step(name, sql, *, materialize=False, release_after=()):
    step = dict(name=name, sql=sql, materialize=materialize)
    if release_after:
        step['release_after'] = list(release_after)
    return step


def _binary(expression, size):
    return f"arrow_cast(decode({expression},'hex'),'FixedSizeBinary({size})')"


def _hash_key(expression, prefix=''):
    return _binary(f"substr(encode(sha256('{prefix}' || {expression}),'hex'),1,16)", 8)


def _lookup_steps(source):
    # DM8.2's fixed lookup spelling; the query remains byte-for-byte intact.
    # Source addresses here are absolute HTTP(S), rather than relative links.
    return [
        _step('lookup_parts', f"""SELECT DISTINCT list_row,url,
            lower(array_element(regexp_match(url,'^([a-zA-Z][a-zA-Z0-9+.-]*)://'),1)) AS scheme,
            regexp_replace(url,'^[a-zA-Z][a-zA-Z0-9+.-]*://','') AS tail FROM {source} WHERE url IS NOT NULL"""),
        _step('lookup_hosts', """SELECT *,array_element(regexp_match(tail,'^([^/?#]*)'),1) AS authority FROM lookup_parts"""),
        _step('lookup_paths', """SELECT *,regexp_replace(substr(tail,length(authority)+1),'#.*$','') AS remainder,
            regexp_replace(lower(authority),'^www[.]','') AS host FROM lookup_hosts"""),
        _step('lookup_values', """SELECT list_row,concat(
            CASE WHEN scheme='http' THEN regexp_replace(host,':80$','')
                 WHEN scheme='https' THEN regexp_replace(host,':443$','') ELSE host END,
            regexp_replace(array_element(regexp_match(remainder,'^([^?]*)'),1),'/$',''),
            coalesce(array_element(regexp_match(remainder,'([?].*)$'),1),'')) AS lookup_url FROM lookup_paths"""),
        _step('lookup_keys_full', f"SELECT {_hash_key('lookup_url', 'lookup:')} AS lookup_key,list_row,lookup_url FROM lookup_values", materialize=True),
        _step('lookup_alias_values', f"""SELECT list_row,{serialization_alias_sql('lookup_url')} AS alias_url
            FROM lookup_keys_full WHERE regexp_like(lookup_url,'{ALIAS_PATTERN}')"""),
        _step('lookup_alias_keys_full', f"SELECT {_hash_key('alias_url', ALIAS_PREFIX)} AS lookup_key,list_row,alias_url FROM lookup_alias_values", materialize=True),
        _step('url_keys', '''SELECT lookup_key,list_row FROM lookup_keys_full
            UNION SELECT lookup_key,list_row FROM lookup_alias_keys_full'''),
    ]


DEFAULT_ROW_GROUP_ROWS = 65_536
# The ballot table needs fewer groups to stay within the shared footer allowance.
AUXILIARY_ROW_GROUP_ROWS = {'member_votes': 131_072}


def _settings(profile, order, *, columns=None, dictionary=(), delta=(), footer_limit=512 << 10,
              row_group_rows=DEFAULT_ROW_GROUP_ROWS):
    return dict(profile=profile, row_group_rows=row_group_rows, order_by=[dict(field=name) for name in order],
        columns=columns or [], dictionary_columns=list(dictionary), delta_columns=list(delta),
        key_column=order[0] if profile == 'lookup' else None, created_by='docspec archive release v1', footer_limit=footer_limit)


# The one map from core release file to the native relation that writes it.
# Write-time checks (archive_schema.publication_checks) read the same relations.
CORE_RELATIONS = {'list': 'ordered', 'detail': 'details', 'links': 'links', 'urls': 'url_keys',
    'sources': 'source_rows', 'recoveries': 'recovery_rows'}


def _core(steps, output,*,lookup_extra=None, as_of=None):
    order = ['filename', 'document_date', 'first_captured', 'doc_key']
    detail_inputs = ','.join('o.'+name for name in dict.fromkeys([*order,*LIST_COLUMNS,'list_row',
        'document_date_source','document_date_status','title_source','in_archive_since','removed_on','review_note','review_decided_at',
        'alternates','package_id','facts',*PAGE_COLUMNS]))
    # Also cover recovered copies, package IDs and inferred dates. Sort on the
    # published values so list_row stays aligned with both native exports.
    limits = document_limits(as_of)
    congress = checked_congress("congress", "document_date", "filename", limits)
    _, cutoff = limits
    steps += [_step('ordered', f"""WITH checked AS (
            SELECT * EXCLUDE(congress,document_date,document_date_source),
                {congress} AS congress,
                CASE WHEN document_date {cutoff} THEN document_date END AS document_date,
                CASE WHEN document_date {cutoff} THEN document_date_source END AS document_date_source
            FROM normalized)
        SELECT *,{DOCUMENT_DATE_STATUS} AS document_date_status,
            cast(row_number() OVER(ORDER BY filename,document_date NULLS LAST,first_captured NULLS LAST,doc_key)-1 AS INT) AS list_row
        FROM checked""", materialize=True),
        _step('source_rows', """SELECT o.list_row,s.*,cast(row_number() OVER(PARTITION BY o.list_row ORDER BY s.is_saved DESC,s.first_seen NULLS LAST,s.url,s.member_path NULLS LAST)-1 AS INT) AS ordinal,
            cast(row_number() OVER(ORDER BY o.list_row,s.is_saved DESC,s.first_seen NULLS LAST,s.url,s.member_path NULLS LAST)-1 AS INT) AS source_index
            FROM (SELECT doc_key,list_row FROM ordered) o JOIN source_input s ON s.doc_key=o.doc_key""", materialize=True),
        _step('source_ranges', 'SELECT doc_key,min(source_index) AS src_start,cast(count(*) AS INT) AS src_len FROM source_rows GROUP BY doc_key'),
        # Keep the document addresses even when the only recovered bytes are unusable.
        _step('recovery_documents', """SELECT o.list_row,r.* FROM (SELECT doc_key,list_row FROM ordered) o
            JOIN recovery_input r ON r.doc_key=o.doc_key""", materialize=True),
        _step('recovery_rows', """SELECT *,cast(row_number() OVER(PARTITION BY list_row ORDER BY recovery_key)-1 AS INT) AS ordinal,
            cast(row_number() OVER(ORDER BY list_row,recovery_key)-1 AS INT) AS recovery_index
            FROM recovery_documents WHERE can_download""", materialize=True),
        _step('recovery_ranges', 'SELECT doc_key,min(recovery_index) AS rec_start,cast(count(*) AS INT) AS rec_len FROM recovery_rows GROUP BY doc_key'),
        # A recovery-only row is found by its link, unless it is an edition moved off its link (ct-u9y4), which
        # carries its body as its one link body and is found by that.
        _step('details', f"""SELECT {detail_inputs},CASE WHEN saved_kind='recovery' AND coalesce(cardinality(o.link_bodies),0)=0 THEN {_hash_key('o.source_url', 'url:')}
            ELSE {_binary('substr(body_hex,1,16)', 8)} END AS link_key,
            {_binary('CASE WHEN can_download THEN body_hex END', 32)} AS saved_body,
            CASE WHEN can_download AND body_hex IS NOT NULL THEN suffix END AS saved_suffix,
            CASE WHEN can_download AND body_hex IS NOT NULL THEN media_type END AS saved_media_type,
            CASE WHEN can_download THEN bytes END AS saved_bytes,
            coalesce(s.src_start,cast(0 AS INT)) AS src_start,coalesce(s.src_len,cast(0 AS INT)) AS src_len,
            coalesce(r.rec_start,cast(0 AS INT)) AS rec_start,coalesce(r.rec_len,cast(0 AS INT)) AS rec_len
            FROM recovery_ranges r RIGHT JOIN (source_ranges s RIGHT JOIN ordered o ON o.doc_key=s.doc_key) ON o.doc_key=r.doc_key""", materialize=True),
        _step('body_links', "SELECT list_row,unnest(link_bodies) AS body_hex FROM ordered"),
        _step('all_links', f"""SELECT {_binary('substr(body_hex,1,16)', 8)} AS link_key,list_row,'body:' || body_hex AS origin FROM body_links
            UNION ALL SELECT {_hash_key('original_url', 'url:')},list_row,'url:' || original_url FROM recovery_documents WHERE keyed"""),
        _step('links', 'SELECT link_key,min(list_row) AS list_row FROM all_links GROUP BY link_key'),
        _step('lookup_sources', "SELECT DISTINCT list_row,url FROM source_rows UNION SELECT DISTINCT list_row,original_url AS url FROM recovery_documents"+((' UNION '+lookup_extra) if lookup_extra else '')),
    ]
    steps += _lookup_steps('lookup_sources')
    specs = [
        ('list', CORE_RELATIONS['list'], _settings('whole', order, columns=LIST_COLUMNS,
            dictionary=LIST_DICTIONARY, delta=['filename', 'title'])),
        ('detail', CORE_RELATIONS['detail'], _settings('ranged', order, columns=DOCUMENT_COLUMNS, dictionary=[*DETAIL_DICTIONARY, *LIST_DICTIONARY], delta=['filename', 'title'])),
        ('links', CORE_RELATIONS['links'], _settings('lookup', ['link_key'])),
        ('urls', CORE_RELATIONS['urls'], _settings('lookup', ['lookup_key', 'list_row'])),
        ('sources', CORE_RELATIONS['sources'], _settings('ranged', ['list_row', 'ordinal'], columns=['list_row', 'ordinal', 'url', 'member_path', 'is_saved', 'first_seen', 'listed_on', 'link_text', 'doc_type', 'posted'])),
        ('recoveries', CORE_RELATIONS['recoveries'], _settings('ranged', ['list_row', 'ordinal'], columns=['list_row', 'ordinal', 'kind', 'body', 'suffix', 'bytes', 'imported_at', 'recovered_url', 'identity_note'], dictionary=['kind', 'suffix'])),
    ]
    outputs = [dict(name=name + '.parquet', path=str(output / (name + '.parquet')), sql='SELECT * FROM ' + table, settings=settings) for name, table, settings in specs]
    return outputs


def _content(path, value):
    data = (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()
    write_atomic_bytes(path,data,fsync_dir=True)
    return dict(name=path.name, sha256=sha256(data).hexdigest(), md5=md5(data).hexdigest(), size=len(data), rows=0, producer='archive', coverage={})


def release_identity(schema_version,files):
    """Hash the one content-only ordered file list declared by DM8.3."""
    identity=[schema_version,[[item['name'],item['sha256'],item['size'],item['rows']] for item in files]]
    return sha256(json.dumps(identity,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _release_schema(available=None, entity_digests=None):
    from viewer_publication.archive_schema import build_schema
    return build_schema(available, entity_digests=entity_digests)


NORMAL_DEFAULTS = dict(body_expected='true', can_download='true', title='cast(NULL AS VARCHAR)', print_number='cast(NULL AS VARCHAR)', title_source='cast(NULL AS VARCHAR)', document_kind=EMPTY_STRINGS,
    document_family=EMPTY_STRINGS, committee_keys=EMPTY_STRINGS, chambers=EMPTY_STRINGS,
    congress='cast(NULL AS SMALLINT)', format="'other'", document_date='cast(NULL AS DATE)',
    first_captured='cast(NULL AS DATE)', date_kind="'unknown'", saved_kind="'original'", hidden='false',
    meeting_keys=EMPTY_STRINGS, measure_keys=EMPTY_STRINGS, bioguide_ids=EMPTY_STRINGS,
    witness_keys=EMPTY_STRINGS, version_keys=EMPTY_STRINGS, suffix="'.gz'", media_type="'application/octet-stream'",
    bytes='cast(0 AS BIGINT)', document_date_source='cast(NULL AS VARCHAR)', in_archive_since='cast(NULL AS DATE)',
    removed_on='cast(NULL AS DATE)', review_note='cast(NULL AS VARCHAR)', review_decided_at='cast(NULL AS DATE)',
    alternates=EMPTY_ALTERNATES, package_id='cast(NULL AS VARCHAR)', facts=EMPTY_FACTS, link_bodies=EMPTY_STRINGS, **PAGE_DEFAULTS)


def _normal(table, **values):
    values = dict(NORMAL_DEFAULTS, **values)
    for name in ['document_kind', 'document_family', 'committee_keys', 'chambers', 'meeting_keys',
                 'measure_keys', 'bioguide_ids', 'witness_keys', 'version_keys', 'link_bodies']:
        values[name] = f"arrow_cast(array_sort(array_distinct(coalesce({values[name]},{EMPTY_STRINGS}))),'List(Utf8)')"
    return 'SELECT ' + ','.join(f'{expression} AS "{name}"' for name, expression in values.items()) + ' FROM ' + table



SPICY_PRODUCER_FAMILIES = {
    'committees.parquet': ('committee-rosters',),
    'members.parquet': ('members',),
    'rosters.parquet': ('committee-rosters',),
    'bills.parquet': ('bill-family', 'roll-call-votes', 'amendments'),
    'nominations.parquet': ('nominations', 'roll-call-votes'),
    'bill_actions.parquet': ('bill-family',),
    'roll_call_votes.parquet': ('roll-call-votes',),
    'member_votes.parquet': ('roll-call-votes',),
}


def _execute(inputs, steps, *, as_of=None, output, scratch, engine, origin, auxiliary=None, capture_scope=None, extra_outputs=(), diagnostics=(), metadata_queries=(), content_files=None, lookup_extra=None, entity_digests=None):
    output.mkdir(parents=True, exist_ok=False)
    # DocSpec owns ordering, key validation and the native result. Its export
    # profiles cannot emit page statistics on every leaf of a bounded group.
    sorted_dir = scratch / 'sorted-release'
    sorted_dir.mkdir()
    outputs = _core(steps, sorted_dir,lookup_extra=lookup_extra, as_of=as_of)
    # Entity files and the capture fixture have their full declared schema,
    # including when this documents-only input provides no rows for them.
    aux_items = list(_auxiliary() if auxiliary is None else auxiliary)
    aux_names = {name for name, _, _, _ in aux_items}
    for name, sql, keys, dictionary in aux_items:
        steps.append(_step(name + '_export', sql, materialize=True))
        outputs.append(dict(name=name + '.parquet', path=str(sorted_dir / (name + '.parquet')), sql='SELECT * FROM ' + name + '_export',
            settings=_settings('whole', keys, dictionary=dictionary,
                               row_group_rows=AUXILIARY_ROW_GROUP_ROWS.get(name, DEFAULT_ROW_GROUP_ROWS))))
    schema = _release_schema([item['name'] for item in outputs], entity_digests)
    if (content_files or {}).get('capture_profile.json',{}).get('version')==2:
        fields=json.loads((ROOT/'model/registries/capture-eligibility-fields.json').read_text())
        next(item for item in schema['files'] if item['name']=='url_state.parquet')['columns'].extend(fields)
    from viewer_publication.archive_schema import publication_checks
    diagnostics = [*diagnostics, *publication_checks(schema, aux_names, published=[item['name'] for item in outputs],
        keyed_documents=origin['kind'] != 'converted_catalog',
        ordered_keys={item['name'].removesuffix('.parquet'):[key['field'] for key in item['settings']['order_by']] for item in outputs},
        input_names={item['name'] for item in inputs})]
    release_settings = {item['name']: item['settings'] for item in outputs}
    outputs.extend(extra_outputs)
    facets = [f"SELECT '{name}' AS facet,cast({name} AS VARCHAR) AS value,count(*) AS count FROM ordered WHERE NOT hidden GROUP BY {name}" for name in ['format', 'congress', 'saved_kind']]
    facets += [f"SELECT '{name}' AS facet,value,count(*) AS count FROM (SELECT unnest({name}) AS value FROM ordered WHERE NOT hidden) GROUP BY value" for name in ['document_kind', 'document_family', 'committee_keys', 'chambers', 'meeting_keys']]
    facets = ' UNION ALL '.join(facets)
    queries = [dict(name='facets', sql='SELECT * FROM (' + facets + ') WHERE value IS NOT NULL ORDER BY facet,value'),
        dict(name='invariants', sql="""SELECT (SELECT count(*) FROM (SELECT doc_key FROM ordered GROUP BY doc_key HAVING count(*)>1)) AS duplicate_documents,
            (SELECT count(*) FROM ordered WHERE body_expected AND (body_hex IS NULL OR length(body_hex)<>64)) AS missing_saved_bodies,
            (SELECT count(*) FROM ordered WHERE body_hex IS NOT NULL AND (bytes IS NULL OR bytes<0)) AS missing_saved_sizes,
            (SELECT count(*) FROM (SELECT link_key FROM all_links GROUP BY link_key HAVING min(origin)<>max(origin))) AS link_collisions,
            (SELECT count(*) FROM (SELECT lookup_key FROM lookup_keys_full GROUP BY lookup_key HAVING min(lookup_url)<>max(lookup_url))) AS lookup_collisions,
            (SELECT count(*) FROM (SELECT lookup_key FROM lookup_alias_keys_full GROUP BY lookup_key HAVING min(alias_url)<>max(alias_url))) AS lookup_alias_collisions,
            (SELECT count(*) FROM (SELECT DISTINCT lookup_key FROM lookup_alias_keys_full) a
                JOIN lookup_keys_full e ON a.lookup_key=e.lookup_key) AS lookup_namespace_collisions""")]
    queries.extend(diagnostics)
    queries.extend(metadata_queries)
    step_names = {s['name'] for s in steps}
    coverage_parts = []
    for name, relation in [('list', None), ('detail', None), ('links', 'links'), ('urls', 'url_keys'), ('sources', 'source_rows'), ('recoveries', 'recovery_rows')]:
        source = 'ordered o' if relation is None else f'ordered o JOIN (SELECT DISTINCT list_row FROM {relation}) r ON o.list_row=r.list_row'
        coverage_parts.append(f"""SELECT '{name}.parquet' AS file,
            min(CASE WHEN o.document_date_status IS DISTINCT FROM 'suspect' THEN o.congress END) AS congress_start,
            max(CASE WHEN o.document_date_status IS DISTINCT FROM 'suspect' THEN o.congress END) AS congress_end,
            min(CASE WHEN o.document_date_status='accepted' THEN o.document_date END) AS date_start,
            max(CASE WHEN o.document_date_status='accepted' THEN o.document_date END) AS date_end FROM {source}""")
    if 'meetings_resolved' in step_names:
        coverage_parts.append("""SELECT 'meetings.parquet' AS file,
            min(coalesce(cast(r.congress AS SMALLINT),o.congress_min)) AS congress_start,
            max(coalesce(cast(r.congress AS SMALLINT),o.congress_max)) AS congress_end,
            min(m.meeting_date) AS date_start,
            max(m.meeting_date) AS date_end
            FROM meetings_export m
            LEFT JOIN meetings_resolved r ON m.event_id=r.event_id
            LEFT JOIN (
                SELECT try_cast(unnest(meeting_keys) AS BIGINT) AS event_id,min(congress) AS congress_min,max(congress) AS congress_max
                FROM ordered WHERE meeting_keys IS NOT NULL GROUP BY 1
            ) o ON m.event_id=o.event_id""")
    else:
        coverage_parts.append("SELECT 'meetings.parquet' AS file,cast(NULL AS SMALLINT) AS congress_start,cast(NULL AS SMALLINT) AS congress_end,min(meeting_date) AS date_start,max(meeting_date) AS date_end FROM meetings_export")
    if 'witnesses' in aux_names and 'meetings_resolved' in step_names:
        coverage_parts.append("""SELECT 'witnesses.parquet' AS file,
            min(coalesce(cast(m.congress AS SMALLINT),o.congress_min,p.congress_min,try_cast((regexp_match(w.package_id,'(?i)^CHRG-([0-9]+)'))[1] AS SMALLINT))) AS congress_start,
            max(coalesce(cast(m.congress AS SMALLINT),o.congress_max,p.congress_max,try_cast((regexp_match(w.package_id,'(?i)^CHRG-([0-9]+)'))[1] AS SMALLINT))) AS congress_end,
            min(coalesce(m.meeting_date,o.date_min,p.date_min)) AS date_start,
            max(coalesce(m.meeting_date,o.date_max,p.date_max)) AS date_end
            FROM witnesses_export w
            LEFT JOIN meetings_resolved m ON w.event_id=m.event_id
            LEFT JOIN (
                SELECT unnest(witness_keys) AS witness_key,min(congress) AS congress_min,max(congress) AS congress_max,
                    min(CASE WHEN document_date_status='accepted' THEN document_date END) AS date_min,max(CASE WHEN document_date_status='accepted' THEN document_date END) AS date_max
                FROM ordered WHERE witness_keys IS NOT NULL GROUP BY 1
            ) o ON w.witness_key=o.witness_key
            LEFT JOIN (
                SELECT package_id,min(congress) AS congress_min,max(congress) AS congress_max,
                    min(CASE WHEN document_date_status='accepted' THEN document_date END) AS date_min,max(CASE WHEN document_date_status='accepted' THEN document_date END) AS date_max
                FROM ordered WHERE package_id IS NOT NULL GROUP BY 1
            ) p ON w.package_id=p.package_id""")
    if 'committees' in aux_names:
        coverage_parts.append("SELECT 'committees.parquet' AS file,cast(NULL AS SMALLINT) AS congress_start,cast(NULL AS SMALLINT) AS congress_end,min(n['start']) AS date_start,max(n['end']) AS date_end FROM (SELECT unnest(names) AS n FROM committees_export WHERE names IS NOT NULL)")
    if 'members' in aux_names:
        coverage_parts.append("SELECT 'members.parquet' AS file,cast(NULL AS SMALLINT) AS congress_start,cast(NULL AS SMALLINT) AS congress_end,min(t['start']) AS date_start,max(t['end']) AS date_end FROM (SELECT unnest(terms) AS t FROM members_export WHERE terms IS NOT NULL)")
    if 'people' in aux_names:
        coverage_parts.append("SELECT 'people.parquet' AS file,cast(NULL AS SMALLINT) AS congress_start,cast(NULL AS SMALLINT) AS congress_end,min(first_seen_date) AS date_start,max(last_seen_date) AS date_end FROM people_export")
    if 'rosters' in aux_names:
        coverage_parts.append("SELECT 'rosters.parquet' AS file,min(congress) AS congress_start,max(congress) AS congress_end,cast(NULL AS DATE) AS date_start,cast(NULL AS DATE) AS date_end FROM rosters_export")
    if 'bills' in aux_names:
        coverage_parts.append("SELECT 'bills.parquet' AS file,min(try_cast(split_part(bill_id,'-',1) AS SMALLINT)) AS congress_start,max(try_cast(split_part(bill_id,'-',1) AS SMALLINT)) AS congress_end,min(introduced) AS date_start,max(introduced) AS date_end FROM bills_export")
    if 'nominations' in aux_names:
        coverage_parts.append("SELECT 'nominations.parquet' AS file,min(try_cast(split_part(nomination_id,'-',1) AS SMALLINT)) AS congress_start,max(try_cast(split_part(nomination_id,'-',1) AS SMALLINT)) AS congress_end,min(received) AS date_start,max(received) AS date_end FROM nominations_export")
    for table,identity,date_field in [('bill_actions','bill_id','action_date'),('roll_call_votes',None,'vote_day'),('member_votes',None,None)]:
        if table in aux_names:
            congress = f"try_cast(split_part({identity},'-',1) AS SMALLINT)" if identity else 'try_cast(congress AS SMALLINT)'
            day = f'try_cast({date_field} AS DATE)' if date_field else 'cast(NULL AS DATE)'
            coverage_parts.append(f"SELECT '{table}.parquet' AS file,min({congress}) AS congress_start,max({congress}) AS congress_end,min({day}) AS date_start,max({day}) AS date_end FROM {table}_export")
    if 'bills' in aux_names:
        queries.append(dict(name='bill_source_updates',sql="SELECT max(try_cast(source_updated_at AS TIMESTAMP WITH TIME ZONE)) AS source_updated_at FROM bills_export"))
    if 'nominations' in aux_names:
        queries.append(dict(name='nomination_source_updates',sql="SELECT max(try_cast(source_updated_at AS TIMESTAMP WITH TIME ZONE)) AS source_updated_at FROM nominations_export"))
    queries.append(dict(name='coverage', sql=' UNION ALL '.join(coverage_parts)))
    queries.append(dict(name='document_dates', sql="""SELECT
        sum(CASE WHEN document_date_status='accepted' THEN 1 ELSE 0 END) AS accepted,
        sum(CASE WHEN document_date_status='suspect' THEN 1 ELSE 0 END) AS suspect,
        sum(CASE WHEN document_date IS NULL THEN 1 ELSE 0 END) AS undated FROM ordered"""))
    spec = retire_relations(dict(scratch=str(scratch / 'native'), inputs=inputs, steps=steps, outputs=outputs, queries=queries))
    spec_path = scratch / 'job.json'
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, separators=(',', ':')))
    from docspec_client.models import DocSpecFailure
    try:
        result = engine.run_job(spec_path)
    except DocSpecFailure as error:
        if error.completed is not None:
            (scratch / 'result.json').write_text(error.stdout)
        raise
    write_atomic_bytes(scratch/'result.json',json.dumps(result,ensure_ascii=False,separators=(',',':')).encode(),fsync_dir=True)
    reports = {query['name']: query['data'] for query in result['queries']}
    invariant_reports = ('invariants', *(query['name'] for query in diagnostics))
    failed_checks = sorted({
        f'{report}.{check}'
        for report in invariant_reports
        for row in reports[report]
        for check, value in row.items()
        if value
    })
    if failed_checks:
        failure_report = json.dumps({'failed_checks': failed_checks}, separators=(',', ':'))
        write_atomic_bytes(scratch/'invariant-failures.json', failure_report.encode(), fsync_dir=True)
        raise ValueError(f"Release key invariant failed ({', '.join(failed_checks)}); native results retained in scratch")
    schema_files = {item['name']: item for item in schema['files']}
    coverage = {row['file']: {key: value for key, value in row.items() if key != 'file'} for row in reports['coverage']}
    if 'bill_source_updates' in reports and 'bills.parquet' in coverage:
        coverage['bills.parquet'].update(source_updated_at=reports['bill_source_updates'][0]['source_updated_at'],source_update_basis='congress_bills.update_date')
    if 'nomination_source_updates' in reports and 'nominations.parquet' in coverage:
        coverage['nominations.parquet'].update(source_updated_at=reports['nomination_source_updates'][0]['source_updated_at'],source_update_basis='nominations.update_date')
    document_dates = {key: int(value or 0) for key, value in reports['document_dates'][0].items()}
    for name in ('list.parquet', 'detail.parquet'):
        if name in coverage:
            coverage[name]['document_dates'] = document_dates
    files = []
    for native in result['outputs']:
        name = native['name']
        if name not in release_settings:
            continue
        entry = write_release_parquet(sorted_dir / name, output / name, release_settings[name], native)
        native['release_encoding'] = dict(entry, source_sha256=native['sha256'])
        (sorted_dir / name).unlink()
        meta = schema_files.get(entry['name'], {})
        file_gaps = list(meta.get('gaps') or origin['gaps'])
        producer = 'spicy-regs' if (entity_digests is not None and entry['name'] in SPICY_PRODUCER_FAMILIES) else 'archive'
        extra_meta = {}
        if producer == 'spicy-regs':
            extra_meta['generations'] = {
                family: entity_digests[family]
                for family in SPICY_PRODUCER_FAMILIES[entry['name']]
                if family in entity_digests
            }
        files.append(dict(entry, row_range=None, shard=None, producer=producer, **extra_meta,
            coverage=dict(coverage.get(entry['name'], dict(congress_start=None, congress_end=None, date_start=None, date_end=None)), gaps=file_gaps)))
    from viewer_publication.archive_schema import validate_parquet_fields
    expected_rows = {f['name']: f['rows'] for f in files}
    validate_parquet_fields(schema, (output / name for name in expected_rows), expected_rows=expected_rows)
    write_atomic_bytes(scratch/'result.json',json.dumps(result,ensure_ascii=False,separators=(',',':')).encode(),fsync_dir=True)
    files.append(_content(output / 'schema.json', schema))
    files.append(_content(output / 'capture_scope.json', dict(version=1, entries=[]) if capture_scope is None else capture_scope))
    for name,value in (content_files or {}).items():
        files.append(_content(output/name,value))
    release_id = release_identity(1,files)
    manifest = dict(schema_version=1, files=files, facet_counts=reports['facets'], release_id=release_id, origin=origin)
    _content(output / 'manifest.json', manifest)
    return manifest


def _auxiliary():
    sittings = _empty_struct(start=TS, end=TS, place='cast(NULL AS VARCHAR)', room='cast(NULL AS VARCHAR)',
        building='cast(NULL AS VARCHAR)', address='cast(NULL AS VARCHAR)')
    committees = _empty_struct(system_code='cast(NULL AS VARCHAR)', role='cast(NULL AS VARCHAR)')
    transcripts = _empty_struct(source='cast(NULL AS VARCHAR)', package_id='cast(NULL AS VARCHAR)', list_row='cast(NULL AS INT)', formats=EMPTY_STRINGS,
                                video_key='cast(NULL AS VARCHAR)', language='cast(NULL AS VARCHAR)', production='cast(NULL AS VARCHAR)')
    videos = _empty_struct(name='cast(NULL AS VARCHAR)', url='cast(NULL AS VARCHAR)', video_key='cast(NULL AS VARCHAR)')
    names = _empty_struct(name='cast(NULL AS VARCHAR)', start='cast(NULL AS DATE)', end='cast(NULL AS DATE)')
    return [
        ('meetings', f"""WITH keys AS (SELECT try_cast(unnest(meeting_keys) AS BIGINT) AS event_id FROM ordered),
            meta AS (SELECT *,true AS has_detail FROM meeting_input UNION ALL SELECT event_id,cast(NULL AS VARCHAR) AS chamber,
                cast(NULL AS VARCHAR) AS title,cast(NULL AS DATE) AS meeting_date,false AS has_detail FROM keys WHERE event_id IS NOT NULL)
            SELECT event_id,max(chamber) AS chamber,
                CASE WHEN max(chamber) IS NOT NULL THEN 'source' WHEN bool_or(has_detail) THEN 'source_chamber_unknown'
                     ELSE 'meeting_detail_missing' END AS chamber_basis,
                max(title) AS title,max(meeting_date) AS meeting_date,
                cast(NULL AS VARCHAR) AS meeting_type,cast(NULL AS SMALLINT) AS session,cast(NULL AS VARCHAR) AS status,
                {sittings} AS sittings,{committees} AS committees,{EMPTY_STRINGS} AS subject_keys,
                {transcripts} AS transcripts,{videos} AS videos,cast(NULL AS SMALLINT) AS congress,{TS} AS congress_gov_updated,
                cast(NULL AS VARCHAR) AS house_xml_updated,cast(NULL AS VARCHAR) AS congress_gov_meeting_type,
                cast(NULL AS VARCHAR) AS access,cast(NULL AS VARCHAR) AS access_basis,cast(NULL AS BOOLEAN) AS not_held,cast(NULL AS BIGINT) AS rescheduled_to,cast(NULL AS VARCHAR) AS rescheduled_basis,
                {NULL_MEETING_DOCUMENT_REFERENCES} AS document_references,
                {EMPTY_UNLISTED_SUBJECTS} AS unlisted_subjects,
                {UNKNOWN_OBSERVATION} AS congress_gov_detail_observation FROM meta GROUP BY event_id""", ['event_id'],
            MEETING_DICTIONARY),
        ('committees', f"""SELECT system_code,name,chamber,cast(NULL AS VARCHAR) AS committee_type,
            cast(NULL AS VARCHAR) AS parent_system_code,{names} AS names,cast(NULL AS VARCHAR) AS website,
            cast(NULL AS BOOLEAN) AS is_current FROM committee_input""", ['system_code'], ['chamber', 'committee_type', 'parent_system_code']),
        ('url_state', f"""SELECT cast(NULL AS VARCHAR) AS requested_url,cast(0 AS INT) AS attempts,
            {TS} AS last_attempt,cast(NULL AS SMALLINT) AS last_status,cast(NULL AS VARCHAR) AS last_outcome,
            {TS} AS last_good_at,{TS} AS next_attempt_at,cast(NULL AS DATE) AS recheck_meeting_date,
            array_slice(make_array(arrow_cast(NULL,'FixedSizeBinary(8)')),1,0) AS linked_from WHERE false""", ['requested_url'], ['last_outcome']),
    ]


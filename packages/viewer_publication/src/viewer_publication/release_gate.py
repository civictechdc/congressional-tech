"""Gates 1 and 2 (ct-tk10) in the publish path: compare with the live release, keep every link key.

`require_release_gates` runs `release_comparison.compare` on the local candidate and the
fetched base (live) release, writes the report, then refuses unless
  - the link rule finds no missing key, no dangling key and no check it could not run (no record
    can override these), and no live link key, lookup key or address answering another file
    unless the record names it, with its live and candidate body, as a correction (ct-4nax), and
  - every non-verified group has a cause record entry with the exact count, every entry names
    an actual group and every correction an actual finding, bound to these two release IDs.
The cause record is committed after a build, so the flow is build -> refuse with report ->
write record -> resume -> pass. The record's truth is not machine-checked: only its counts,
named bodies, binding and evidence custody are. See release_comparison for what the
comparison cannot see.

`prior_links` builds the retired-key ledger inputs (data model §8.2) from the base release
and, when the base has no ledger, the explicitly named earlier releases.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import gzip
from io import BytesIO
import json
import os
from pathlib import Path, PureWindowsPath
import posixpath
import re
import sys
from urllib.request import Request, urlopen

import pyarrow as pa
import pyarrow.parquet as pq

from viewer_publication.release_comparison import ATTEMPTED_URLS, QUEUED_URLS

DIGEST = re.compile('[0-9a-f]{64}')
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
TICKET = re.compile('[a-z][a-z0-9]{1,11}-[a-z0-9]{4}')
ROOT = Path(__file__).resolve().parents[4]  # the checkout running the gate
TICKETS = ROOT / '.tickets'
IMMUTABLE_EVIDENCE = ('model/jobs/release-causes/', 'docs/measurements/')
# ct-4nax: what a cause record's correction may name, as {kind: (field prefix in link_rule, plural)}.
CORRECTED = {'link_key': ('', 'link keys'), 'lookup_key': ('lookup_', 'lookup keys'), 'address': ('address_', 'addresses')}
CORRECTION_FIELDS = {'kind', 'key', 'live_body', 'candidate_body', 'decision', 'tickets'}
LEDGER_FILES = ('manifest.json', 'links.parquet', 'detail.parquet', 'list.parquet', 'sources.parquet')
PRIOR_LINKS = pa.schema([('link_key', pa.binary(8)), ('release_rank', pa.int16()), ('release_id', pa.string()),
                         ('list_row', pa.int32()), ('primary_key', pa.binary(8)), ('filename', pa.string())])
PRIOR_SOURCES = pa.schema([('release_rank', pa.int16()), ('list_row', pa.int32()), ('url', pa.string()),
                           ('member_path', pa.string())])
RETIRED = pa.schema([('link_key', pa.binary(8)), ('successor_key', pa.binary(8)),
                     ('last_release_id', pa.string()), ('last_filename', pa.string()),
                     ('address_versions', pa.list_(pa.binary(8)))])
PRIOR_WITNESSES = pa.schema([
    ('witness_key', pa.string()), ('occasion', pa.string()), ('event_id', pa.int64()), ('package_id', pa.string()),
    ('bioguide_id', pa.string()), ('matched_bioguide_id', pa.string()), ('name', pa.string()),
    ('rank', pa.string()), ('credentials', pa.string()),
    ('position', pa.string()), ('organization', pa.string()), ('on_behalf_of', pa.string()),
    ('location', pa.string()), ('panel', pa.string()), ('panel_order', pa.int16()), ('display_order', pa.int16()),
    ('witness_type', pa.string()), ('testified', pa.bool_()), ('source', pa.string()), ('source_locator', pa.string()),
    ('record_sha', pa.binary(32)), ('superseded_by', pa.string()), ('person_key', pa.string()),
    ('listing_status', pa.string()), ('last_listed_on', pa.date32()), ('unlisted_since', pa.date32()),
    ('unlisted_by_record_sha', pa.string()),
])
BASE_WITNESS_KEY_MAP = pa.schema([
    ('old_key', pa.string()), ('witness_key', pa.string()), ('status', pa.string()), ('basis', pa.string()),
    ('candidate_keys', pa.list_(pa.string())), ('occasion', pa.string()), ('source', pa.string()),
])
PRIOR_PEOPLE = pa.schema([
    ('person_key', pa.string()), ('bioguide_id', pa.string()), ('name', pa.string()),
    ('rank', pa.string()), ('ranks', pa.list_(pa.string())), ('credentials', pa.string()),
    ('name_variants', pa.list_(pa.string())), ('organization', pa.string()),
    ('organizations', pa.list_(pa.string())), ('positions', pa.list_(pa.string())),
    ('grouping_basis', pa.string()), ('appearance_count', pa.int32()),
    ('hearing_count', pa.int32()), ('first_seen_date', pa.date32()), ('last_seen_date', pa.date32()),
    ('witness_keys', pa.list_(pa.string())), ('release_id', pa.string()),
])
BASE_PERSON_ALIASES = pa.schema([
    ('old_person_key', pa.string()), ('person_key', pa.string()), ('status', pa.string()),
    ('kind', pa.string()), ('decision_id', pa.string()), ('last_release_id', pa.string()),
    ('candidate_keys', pa.list_(pa.string())),
])
PRIOR_ORGANIZATIONS = pa.schema([
    ('org_id', pa.string()), ('display_name', pa.string()), ('kind', pa.string()),
    ('taxonomy_parent', pa.string()), ('taxonomy_category', pa.string()), ('parent_org_id', pa.string()),
    ('appearance_count', pa.int64()), ('bag_keys', pa.list_(pa.string())), ('string_keys', pa.list_(pa.string())),
    ('anchor', pa.string()), ('has_conflict', pa.bool_()),
])
PRIOR_ORGANIZATION_REDIRECTS = pa.schema([
    ('old_org_id', pa.string()), ('org_id', pa.string()), ('event', pa.string()), ('release', pa.string()),
])
PRIOR_WITNESS_ORGANIZATIONS = pa.schema([
    ('witness_key', pa.string()), ('field', pa.string()), ('org_id', pa.string()),
    ('bag_key', pa.string()), ('string_key', pa.string()), ('raw_text', pa.string()),
])
PRIOR_ORG_REGISTRY_MATCHES = pa.schema([
    ('string_key', pa.string()), ('org_id', pa.string()), ('method', pa.string()), ('evidence', pa.string()),
])


def _sha(value, what):
    if not isinstance(value, str) or DIGEST.fullmatch(value) is None:
        raise ValueError(f'{what} must be a lowercase SHA-256')
    return value


def fetch_release(read, release_id, dest, names=None, *, candidate_dir=None, candidate_manifest=None,
                  include_search_index=False, skip_unchanged=False):
    """Copy a published release's files, each checked against its manifest entry.

    `read(name)` returns a binary stream for one file of the release. The manifest must
    hash to `release_id` (data model §8.3), so a wrong release or a changed file refuses.
    Existing identical files are kept, so a resumed publish does not download them again.
    When `names` is omitted, `search_index.sqlite` is skipped by default unless
    `include_search_index=True`. When `candidate_dir` or `candidate_manifest` is supplied,
    files whose manifest SHA-256 and size match the candidate are not re-downloaded.
    """
    from congress_api.retention.derived_files import copy_checked
    from viewer_publication.archive_format import release_identity
    _sha(release_id, 'Release ID')
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with read('manifest.json') as stream:
        raw = stream.read(4 << 20)
    manifest = json.loads(raw)
    if manifest.get('release_id') != release_id or release_identity(manifest['schema_version'], manifest['files']) != release_id:
        raise ValueError(f'Fetched manifest does not identify release {release_id}')
    entries = {item['name']: item for item in manifest['files']}
    if names is None:
        wanted = [name for name in entries if include_search_index or name != 'search_index.sqlite']
    else:
        wanted = [n for n in names if n != 'manifest.json']
    candidate_entries = {}
    if candidate_manifest is not None:
        candidate_entries = {item['name']: item for item in candidate_manifest.get('files', [])}
    elif candidate_dir is not None:
        cand_manifest_path = Path(candidate_dir) / 'manifest.json'
        if cand_manifest_path.is_file():
            candidate_entries = {item['name']: item for item in json.loads(cand_manifest_path.read_text()).get('files', [])}
    for name in wanted:
        if name not in entries:
            if names is not None and name in LEDGER_FILES:
                raise ValueError(f'Release {release_id[:12]} has no {name}')
            continue
        item = entries[name]
        if (dest / name).is_file():
            from congress_api.retention.provenance import file_pin
            if file_pin(dest / name) == dict(sha256=item['sha256'], size=item['size']):
                continue  # already held with the manifest's identity: no second download
            raise ValueError(f'Retained {release_id[:12]}/{name} differs from its manifest entry')
        cand_item = candidate_entries.get(name)
        if cand_item and cand_item.get('sha256') == item['sha256'] and cand_item.get('size') == item['size']:
            if skip_unchanged or candidate_dir is None:
                continue
            cand_path = Path(candidate_dir) / name
            if cand_path.is_file():
                from congress_shared.custody import hardlink_verified_file
                try:
                    hardlink_verified_file(cand_path, dest / name,
                                           expected_sha256=item['sha256'], expected_bytes=item['size'])
                except ValueError:
                    pass
                else:
                    continue
        with read(name) as stream:
            copy_checked(stream, dest / name, size=item['size'], expected=dict(sha256=item['sha256'], bytes=item['size']),
                         key=f'{release_id[:12]}/{name}', exclusive=True)
    target = dest / 'manifest.json'
    if not target.exists():
        target.write_bytes(raw)
    elif target.read_bytes() != raw:
        raise ValueError('Fetched manifest differs from the retained copy')
    return manifest


def origin_reader(origin, release_id):
    """Public HTTPS reads for the offline CLI; the publish job passes its R2 client instead."""
    from viewer_publication.receipt_pins import PREFIX
    # The public origin refuses urllib's default agent; name this tool instead.
    return lambda name: urlopen(Request(f'{origin.rstrip("/")}/{PREFIX}{release_id}/{name}',
                                        headers={'User-Agent': 'congressional-tech-release-gate/1'}), timeout=120)


def client_reader(client, bucket, release_id):
    from viewer_publication.receipt_pins import PREFIX
    return lambda name: client.get_object(Bucket=bucket, Key=f'{PREFIX}{release_id}/{name}')['Body']


def _write_prior_table(source_path, out_path, schema, defaults=None):
    defaults = defaults or {}
    if not Path(source_path).exists():
        pq.write_table(schema.empty_table(), out_path)
        return
    held = pq.read_table(source_path)
    cols = []
    for field in schema:
        if field.name in held.column_names:
            col = held[field.name]
            if pa.types.is_dictionary(col.type):
                col = col.dictionary_decode()
            cols.append(col.cast(field.type))
        elif field.name in defaults:
            cols.append(pa.array([defaults[field.name]] * len(held), type=field.type))
        else:
            cols.append(pa.nulls(len(held), field.type))
    pq.write_table(pa.table(cols, schema=schema), out_path)


def prior_links(base_dir, history_dirs, out_dir):
    """Write prior_links.parquet (one row per key per release), prior_sources.parquet (each
    prior row's addresses, for the address successor rule), base_retired.parquet, and the
    live witness/person tables for carried entity keys (ct-46f3, ct-ha10).

    O(total link rows) in pyarrow, about 1.7M rows for 448651e7 plus three earlier releases.
    A release whose detail lacks `link_key` (pre-keyed detail) gives a null primary key, so
    its keys can still redirect through a sibling key.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    parts, addresses = [], []
    for rank, directory in enumerate([Path(base_dir), *map(Path, history_dirs)]):
        sources = pq.read_table(directory / 'sources.parquet', columns=['list_row', 'url', 'member_path'])
        addresses.append(pa.table([pa.array([rank] * len(sources), pa.int16()), sources['list_row'].cast(pa.int32()),
                                   sources['url'].cast(pa.string()), sources['member_path'].cast(pa.string())], schema=PRIOR_SOURCES))
        release_id = json.loads((directory / 'manifest.json').read_text())['release_id']
        links = pq.read_table(directory / 'links.parquet', columns=['link_key', 'list_row'])
        rows = links['list_row']
        filenames = pq.read_table(directory / 'list.parquet', columns=['filename'])['filename'].take(rows)
        detail_fields = pq.read_schema(directory / 'detail.parquet').names
        primary = (pq.read_table(directory / 'detail.parquet', columns=['link_key'])['link_key'].take(rows)
                   if 'link_key' in detail_fields else pa.nulls(len(links), pa.binary(8)))
        parts.append(pa.table([links['link_key'].cast(pa.binary(8)), pa.array([rank] * len(links), pa.int16()),
                               pa.array([release_id] * len(links), pa.string()), rows.cast(pa.int32()),
                               primary.cast(pa.binary(8)), filenames.cast(pa.string())], schema=PRIOR_LINKS))
    prior = out_dir / 'prior_links.parquet'
    pq.write_table(pa.concat_tables(parts) if parts else PRIOR_LINKS.empty_table(), prior)
    pq.write_table(pa.concat_tables(addresses) if addresses else PRIOR_SOURCES.empty_table(), out_dir / 'prior_sources.parquet')
    retired = out_dir / 'base_retired.parquet'
    base_dir = Path(base_dir)
    source = base_dir / 'retired_links.parquet'
    if source.exists():
        held = pq.read_table(source)
        if 'address_versions' not in held.column_names:  # ledgers written before the column
            held = held.append_column('address_versions', pa.nulls(len(held), pa.list_(pa.binary(8))))
        pq.write_table(held.select(RETIRED.names).cast(RETIRED), retired)
    else:
        pq.write_table(RETIRED.empty_table(), retired)
    base_release_id = json.loads((base_dir / 'manifest.json').read_text())['release_id']
    _write_prior_table(base_dir / 'witnesses.parquet', out_dir / 'prior_witnesses.parquet',
                       PRIOR_WITNESSES, defaults={'listing_status': 'listed'})
    _write_prior_table(base_dir / 'witness_key_map.parquet', out_dir / 'base_witness_key_map.parquet', BASE_WITNESS_KEY_MAP)
    _write_prior_table(base_dir / 'people.parquet', out_dir / 'prior_people.parquet',
                       PRIOR_PEOPLE, defaults={'release_id': base_release_id, 'ranks': []})
    _write_prior_table(base_dir / 'person_aliases.parquet', out_dir / 'base_person_aliases.parquet', BASE_PERSON_ALIASES)
    _write_prior_table(base_dir / 'organizations.parquet', out_dir / 'prior_organizations.parquet',
                       PRIOR_ORGANIZATIONS, defaults={'bag_keys': [], 'string_keys': [], 'has_conflict': False})
    _write_prior_table(base_dir / 'organization_redirects.parquet', out_dir / 'prior_organization_redirects.parquet',
                       PRIOR_ORGANIZATION_REDIRECTS)
    _write_prior_table(base_dir / 'witness_organizations.parquet', out_dir / 'prior_witness_organizations.parquet',
                       PRIOR_WITNESS_ORGANIZATIONS)
    _write_prior_table(base_dir / 'witness_organizations.parquet', out_dir / 'prior_org_registry_matches.parquet',
                       PRIOR_ORG_REGISTRY_MATCHES)
    return prior, retired


def ledger_inputs(directory, *, prior_links=None, base_retired=None, prior_witnesses=None,
                  base_witness_key_map=None, prior_people=None, base_person_aliases=None,
                  base_release_id=None):
    """Model inputs for retired-links.sql and carried entity keys; absent inputs mean an empty ledger, never a guess."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    inputs = []
    def _sibling(name, explicit):
        if explicit is not None:
            return explicit
        if prior_links is None:
            return None
        candidate = Path(prior_links).with_name(f'{name}.parquet')
        return candidate if candidate.exists() else None
    # Sibling files sit beside prior_links when written by prior_links().
    prior_sources = None if prior_links is None else Path(prior_links).with_name('prior_sources.parquet')
    entries = (
        ('prior_links', prior_links, PRIOR_LINKS),
        ('prior_sources', prior_sources, PRIOR_SOURCES),
        ('base_retired', base_retired, RETIRED),
        ('prior_witnesses', _sibling('prior_witnesses', prior_witnesses), PRIOR_WITNESSES),
        ('base_witness_key_map', _sibling('base_witness_key_map', base_witness_key_map), BASE_WITNESS_KEY_MAP),
        ('prior_people', _sibling('prior_people', prior_people), PRIOR_PEOPLE),
        ('base_person_aliases', _sibling('base_person_aliases', base_person_aliases), BASE_PERSON_ALIASES),
    )
    for name, path, schema in entries:
        if path is None:
            path = directory / f'{name}.parquet'
            pq.write_table(schema.empty_table(), path)
        elif not pq.read_schema(path).equals(schema):
            raise ValueError(f'Ledger input {name} has an unexpected schema')
        inputs.append(dict(name=name, kind='parquet', path=str(Path(path).resolve())))
    return inputs


def require_ledger_history(base_dir, link_history):
    """A base without a ledger needs the earlier releases named; a base with one needs none."""
    has_ledger = (Path(base_dir) / 'retired_links.parquet').exists()
    if has_ledger and link_history:
        raise ValueError('The base release carries retired_links; link_history must be empty')
    if not has_ledger and not link_history:
        raise ValueError('The base release has no retired_links; the publish must name link_history')


def fetch_base(read_release, release_id, work, link_history=(), *, previous_release_id=None):
    """Fetch the live release and, without its own ledger, the named history; build the ledger inputs.

    `read_release(release_id)` returns a reader for that release's files. A base without a
    ledger needs link_history to continue the pointer's chain: its first entry must be the
    pointer's previous_release_id, and every named release must be readable. Releases older
    than the previous one carry no recorded predecessor, so the rest of the list is the
    publish spec's statement, checked only by manifest identity.
    Returns (base_dir, prior_links, base_retired, history_dirs), or Nones when nothing is live.
    """
    if release_id is None:
        if link_history:
            raise ValueError('link_history names earlier releases, but nothing is live')
        return None, None, None, []
    work = Path(work)
    base = work / 'base-release'
    # Only what the ledger reads; publish_candidate completes the copy for gate 1 only when
    # a new release is actually published, so an input-unchanged skip reads no more.
    fetch_release(read_release(release_id), release_id, base,
                  (*LEDGER_FILES, 'retired_links.parquet', 'witnesses.parquet',
                   'witness_key_map.parquet', 'people.parquet', 'person_aliases.parquet',
                   'organizations.parquet', 'organization_redirects.parquet', 'witness_organizations.parquet'))
    require_ledger_history(base, link_history)
    if link_history and previous_release_id is not None and link_history[0] != previous_release_id:
        raise ValueError(f'link_history must start with the live pointer\'s previous release {previous_release_id[:12]}')
    history = []
    for earlier in link_history:
        target = work / 'link-history' / _sha(earlier, 'link_history release')
        try:
            fetch_release(read_release(earlier), earlier, target, LEDGER_FILES)
        except Exception as error:
            raise ValueError(f'link_history release {earlier[:12]} is absent or unreadable') from error
        history.append(target)
    prior, retired = prior_links(base, history, work / 'ledger')
    return base, prior, retired, history


def _tickets(entry, name, *, needed_by=None, tracked=None):
    """An entry's ticket ids; `needed_by` names the kind of entry that must have at least one."""
    tickets = entry.get('tickets', [])
    if not isinstance(tickets, list) or any(not isinstance(t, str) or TICKET.fullmatch(t) is None for t in tickets):
        raise ValueError(f'Cause entry tickets must be ticket ids: {name}')
    if needed_by and not tickets:
        raise ValueError(f'{needed_by} needs a ticket: {name}')
    if tracked is None:
        missing = [t for t in tickets if not (TICKETS / f'{t}.md').is_file()]
    else:
        missing = [t for t in tickets if f'.tickets/{t}.md' not in tracked]
    if missing:
        raise ValueError(f'Tickets have no file in {TICKETS}: {", ".join(missing)} ({name})')
    return tickets


def _wanted_bodies(entry):
    value = entry['candidate_body']
    return value if isinstance(value, list) else [value]


def _corrections(record, tracked):
    """Validate the record's `corrections` (ct-4nax): each names one link-rule finding exactly.

    An entry is {kind, key, live_body, candidate_body, decision, tickets} and nothing else: kind is
    one of CORRECTED, key is printed as the report prints it (16 hex for a link or lookup key, the
    address otherwise), live_body is a SHA-256, candidate_body is a SHA-256 (or, for a lookup_key
    or address reaching multiple candidate files, a sorted list of at least two distinct SHA-256s).
    A null candidate identifies a withdrawn primary and requires the reviewed unusable body.
    The decision says what was corrected and by which permanent record, and every ticket is a file
    in this checkout's .tickets. One entry per (kind, key, live body).
    """
    corrections = record.get('corrections', [])
    if not isinstance(corrections, list):
        raise ValueError('Cause record corrections must be a list')
    seen = set()
    reviewed_unusable = None
    for entry in corrections:
        if not isinstance(entry, dict) or set(entry) != CORRECTION_FIELDS:
            raise ValueError(f'A correction has exactly the fields {", ".join(sorted(CORRECTION_FIELDS))}: {entry}')
        kind, key = entry['kind'], entry['key']
        name = f'{kind} {key}'
        if kind not in CORRECTED:
            raise ValueError(f'Correction kind must be one of {", ".join(CORRECTED)}: {name}')
        if not isinstance(key, str) or (re.fullmatch('[0-9a-f]{16}', key) is None if kind != 'address' else not key.strip()):
            raise ValueError(f'Correction key must be printed as the report prints it: {name}')
        _sha(entry['live_body'], f'Correction live_body of {name}')
        cand = entry['candidate_body']
        if cand is None:
            if reviewed_unusable is None:
                registry = ROOT / 'model/registries/unusable-downloads.json'
                reviewed_unusable = {r['body_sha'] for r in json.loads(registry.read_text())
                    if r.get('reason') and r.get('evidence')} if registry.is_file() else set()
            if entry['live_body'] not in reviewed_unusable:
                raise ValueError(f'Withdrawal requires a reviewed unusable download for {name}')
        elif kind != 'link_key' and isinstance(cand, list):
            for item in cand:
                _sha(item, f'Correction candidate_body of {name}')
            if len(cand) < 2 or cand != sorted(set(cand)):
                raise ValueError(f'Correction candidate_body of {name} must be a SHA-256 or a sorted list of at least two distinct SHA-256s')
        else:
            _sha(cand, f'Correction candidate_body of {name}')
        if not isinstance(entry['decision'], str) or not entry['decision'].strip():
            raise ValueError(f'A correction needs its decision: {name}')
        _tickets(entry, name, needed_by='A correction', tracked=tracked)
        if (kind, key, entry['live_body']) in seen:
            raise ValueError(f'Duplicate correction: {name} from {entry["live_body"]}')
        seen.add((kind, key, entry['live_body']))


def cause_evidence_pin(path, *, root=ROOT):
    """Write checkout files relative to the repository that owns the record."""
    from congress_api.retention.provenance import file_pin
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(root))
    name = path.relative_to(root) if path.is_relative_to(root) else path
    return dict(path=name.as_posix(), **file_pin(path))


def repository_evidence_path(name, *, require_relative=False):
    """Recover immutable Git paths from pins written with an older checkout's prefix."""
    path = Path(name)
    if not path.is_absolute() and PureWindowsPath(name).is_absolute():
        path = PureWindowsPath(name)
    if path.is_absolute():
        suffix = re.search(r'/(model/jobs/release-causes/evidence/.+|docs/measurements/.+)$',
                           posixpath.normpath(path.as_posix()), re.DOTALL)
        if suffix:
            if require_relative:
                raise ValueError(f'Cause evidence requires a repository-relative path: {name}')
            return suffix[1]
    return Path(os.path.relpath(name)).as_posix()


def repository_evidence(pins, tracked, *, check_sources, require_relative=False):
    """Select evidence a Git checkout can verify. Historical source pins describe the original release."""
    for name, digest, size in pins:
        path = repository_evidence_path(name, require_relative=require_relative)
        if path.startswith(IMMUTABLE_EVIDENCE):
            if path not in tracked:
                raise ValueError(f'Missing tracked cause evidence: {path}')
        elif not (check_sources and path in tracked):
            continue
        yield path, digest, size


DECLARED_CHANGES_PATH = ROOT / 'model/jobs/declared-changes.json'
ISO_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
HARD_RELATIONSHIP_INVARIANTS = (
    'lost_witness_keys', 'lost_person_keys', 'lost_org_keys', 'mismatched_reviewed_person_sources',
)
TABLE_RELATIONSHIP_INVARIANTS = {
    'witnesses.parquet': ('lost_witness_keys',),
    'people.parquet': ('lost_person_keys', 'mismatched_reviewed_person_sources'),
    'organizations.parquet': ('lost_org_keys',),
}


def load_causes(pin, *, tracked=None):
    """Check the record and its evidence. A Git binding check can read only repository evidence."""
    from congress_shared.custody import file_identity, verify_local_file
    if isinstance(pin, str):
        path = Path(pin)
        verified = file_identity(path)
    elif isinstance(pin, dict) and isinstance(pin.get('path'), str):
        path = Path(pin['path'])
        if 'sha256' in pin or 'size' in pin:
            if not (isinstance(pin.get('sha256'), str) and type(pin.get('size')) is int):
                raise ValueError('Cause record pin requires both sha256 and integer size when pinned')
            verified = verify_local_file(path, pin['sha256'], pin['size'])
        elif set(pin) == {'path'}:
            verified = file_identity(path)
        else:
            raise ValueError('Cause record pin has unknown fields')
    else:
        raise ValueError('Cause record pin must be a path or object with path')
    record = json.loads(path.read_bytes())
    verified.require(path)
    evidence = validate_cause_record(record, tracked=tracked)
    if tracked is not None:
        evidence = repository_evidence(evidence, tracked, check_sources=True)
    for name, digest, size in evidence:
        verify_local_file(repository_evidence_path(name), digest, size)
    return record


def validate_declared_changes(doc):
    """Validate bounded pre-declarable changes from model/jobs/declared-changes.json."""
    if (not isinstance(doc, dict) or set(doc) != {'version', 'changes'}
            or type(doc.get('version')) is not int or doc['version'] != 1
            or not isinstance(doc.get('changes'), list)):
        raise ValueError('declared-changes.json requires version 1 and a changes list')
    seen_ids = set()
    allowed_entry_keys = {'id', 'ticket', 'reason', 'allowed_groups', 'applies_only_to_live_release', 'expires_on'}
    for entry in doc['changes']:
        if not isinstance(entry, dict) or set(entry) - allowed_entry_keys:
            raise ValueError('Invalid declared change entry')
        for field in ('id', 'ticket', 'reason'):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f'Declared change requires non-empty {field}')
        if entry['id'] in seen_ids:
            raise ValueError(f'Duplicate declared change id: {entry["id"]}')
        seen_ids.add(entry['id'])
        has_live = 'applies_only_to_live_release' in entry
        has_expiry = 'expires_on' in entry
        if not (has_live or has_expiry):
            raise ValueError(f'Declared change {entry["id"]} must specify applies_only_to_live_release and/or expires_on')
        if has_live:
            _sha(entry['applies_only_to_live_release'], 'Declared change applies_only_to_live_release')
        if has_expiry:
            expires_on = entry['expires_on']
            if not isinstance(expires_on, str) or ISO_DATE.fullmatch(expires_on) is None:
                raise ValueError(f'Declared change {entry["id"]} expires_on must be an ISO date YYYY-MM-DD')
            try:
                date.fromisoformat(expires_on)
            except ValueError as exc:
                raise ValueError(f'Declared change {entry["id"]} expires_on must be a valid ISO date YYYY-MM-DD') from exc
        groups = entry.get('allowed_groups')
        if not isinstance(groups, list) or not groups:
            raise ValueError(f'Declared change {entry["id"]} requires a non-empty allowed_groups list')
        for item in groups:
            if not isinstance(item, dict) or set(item) != {'file', 'group', 'cause', 'max_count'}:
                raise ValueError(f'Declared change {entry["id"]} has invalid allowed_groups entry')
            for field in ('file', 'group', 'cause'):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise ValueError(f'Declared change {entry["id"]} allowed_groups requires non-empty {field}')
            if '|' in item['file'] or '|' in item['group']:
                raise ValueError(f'Declared change {entry["id"]} file/group must not contain |')
            if type(item.get('max_count')) is not int or item['max_count'] < 0:
                raise ValueError(f'Declared change {entry["id"]} max_count must be a non-negative integer')
    return doc


def load_declared_changes(path=DECLARED_CHANGES_PATH):
    """Load and validate declared-changes.json if present; return None when absent."""
    target = Path(path)
    if not target.exists():
        return None
    if target.is_symlink():
        raise ValueError(f'Declared changes file must not be a symlink: {target}')
    return validate_declared_changes(json.loads(target.read_text(encoding='utf-8')))


def _hard_invariant_failures(report, relationship_invariants=None):
    """Return refusal strings if any link or relationship hard invariant fails."""
    failures = []
    rule = report.get('link_rule')
    if not isinstance(rule, dict):
        failures.append('declared changes refused: link_rule missing from release gate report')
    else:
        if rule.get('ok') is not True:
            failures.append('declared changes refused: link_rule.ok is not true')
        for key in ('missing', 'dangling', 'published_and_retired'):
            val = rule.get(key)
            if type(val) is not int or val != 0:
                failures.append(f'declared changes refused: link_rule.{key} is {val!r} (must be 0)')
    rel = relationship_invariants if relationship_invariants is not None else report.get('relationship_invariants')
    if rel is None or not isinstance(rel, dict) or not rel:
        failures.append('declared changes refused: relationship_invariants is missing, empty, or invalid')
    elif '_error' in rel:
        failures.append(f'declared changes refused: {rel["_error"]}')
    else:
        files = report.get('files') if isinstance(report.get('files'), dict) else {}
        required = []
        for table_name, inv_keys in TABLE_RELATIONSHIP_INVARIANTS.items():
            if table_name in files:
                required.extend(inv_keys)
        checked = set()
        for key in required:
            checked.add(key)
            if key not in rel:
                failures.append(f'declared changes refused: relationship_invariants missing {key}')
            elif type(rel[key]) is not int or rel[key] != 0:
                failures.append(f'declared changes refused: {key} is {rel[key]!r} (must be 0)')
        for key in HARD_RELATIONSHIP_INVARIANTS:
            if key not in checked and key in rel and (type(rel[key]) is not int or rel[key] != 0):
                failures.append(f'declared changes refused: {key} is {rel[key]!r} (must be 0)')
    return failures


def evaluate_declared_changes(report, declared, *, live_release_id=None, relationship_invariants=None,
                              failing_groups=None, today=None):
    """Match failing groups against active bounded rules in declared-changes.json.

    Every rule must bind to an exact ``applies_only_to_live_release`` and/or an
    ISO ``expires_on`` date (UTC) so it expires permanently once out of scope.
    Returns (entries, reasons, summary). Fails closed on any hard invariant failure,
    any undeclared group, duplicate active rule, or abs(count) > max_count.
    """
    validate_declared_changes(declared)
    live = live_release_id if live_release_id is not None else report.get('base_release')
    if today is None:
        today_utc = datetime.now(timezone.utc).date()
    elif isinstance(today, str) and ISO_DATE.fullmatch(today) is not None:
        today_utc = date.fromisoformat(today)
    elif type(today) is date:
        today_utc = today
    else:
        raise ValueError(f'Invalid today date for declared changes: {today!r}')
    active_rules = {}
    ignored = []
    for entry in declared['changes']:
        if 'applies_only_to_live_release' in entry and live != entry['applies_only_to_live_release']:
            ignored.append(entry['id'])
            continue
        if 'expires_on' in entry and today_utc > date.fromisoformat(entry['expires_on']):
            ignored.append(entry['id'])
            continue
        for item in entry['allowed_groups']:
            key = (item['file'], item['group'], item['cause'])
            if key in active_rules:
                return [], [f'declared changes refused: duplicate active rule for {item["file"]}|{item["group"]}|{item["cause"]}'], {
                    'matched': [], 'ignored_superseded': ignored, 'hard_invariants_ok': False,
                }
            active_rules[key] = dict(change_id=entry['id'], ticket=entry['ticket'], reason=entry['reason'],
                                     max_count=item['max_count'])
    if not active_rules:
        return [], [], {'matched': [], 'ignored_superseded': ignored, 'hard_invariants_ok': True}
    groups = report.get('failing', []) if failing_groups is None else list(failing_groups)
    verified_candidates = []
    files = report.get('files') if isinstance(report.get('files'), dict) else {}
    for file_name, facts in files.items():
        if not isinstance(facts, dict):
            continue
        for raw_group in facts.get('groups', ()):
            if (raw_group.get('status') != 'verified'
                    or raw_group.get('refetch_only')
                    or (file_name == 'recordings.parquet' and raw_group.get('group') == 'added keys')):
                continue
            key = (file_name, raw_group['group'], raw_group['cause'])
            if key in active_rules:
                verified_candidates.append(dict(raw_group, file=file_name))
    if not groups and not verified_candidates:
        return [], [], {'matched': [], 'ignored_superseded': ignored, 'hard_invariants_ok': True}
    invariant_failures = _hard_invariant_failures(report, relationship_invariants=relationship_invariants)
    if invariant_failures:
        return [], invariant_failures, {'matched': [], 'ignored_superseded': ignored, 'hard_invariants_ok': False}
    entries, reasons, matched = [], [], []
    for g in groups:
        key = (g['file'], g['group'], g['cause'])
        gid = group_id(g)
        count = g['count']
        rule = active_rules.get(key)
        if rule is None:
            reasons.append(f'declared changes: undeclared failing group {gid} ({count})')
            continue
        if abs(count) > rule['max_count']:
            reasons.append(f'declared changes: {gid} count {count} exceeds max_count {rule["max_count"]} '
                           f'(change {rule["change_id"]})')
            continue
        matched.append(dict(change_id=rule['change_id'], ticket=rule['ticket'], reason=rule['reason'],
                            id=gid, file=g['file'], group=g['group'], cause=g['cause'],
                            count=count, max_count=rule['max_count']))
        entries.append(dict(id=gid, count=count, disposition='explained', cause=rule['reason'],
                            tickets=[rule['ticket']], declared_change_id=rule['change_id'], automatic=True))
    for g in verified_candidates:
        key = (g['file'], g['group'], g['cause'])
        gid = group_id(g)
        count = g['count']
        rule = active_rules[key]
        if abs(count) > rule['max_count']:
            reasons.append(f'declared changes: {gid} count {count} exceeds max_count {rule["max_count"]} '
                           f'(change {rule["change_id"]})')
            continue
        matched.append(dict(change_id=rule['change_id'], ticket=rule['ticket'], reason=rule['reason'],
                            id=gid, file=g['file'], group=g['group'], cause=g['cause'],
                            count=count, max_count=rule['max_count'], verified=True))
    if reasons:
        return [], reasons, {'matched': matched, 'ignored_superseded': ignored, 'hard_invariants_ok': True}
    return entries, [], {'matched': matched, 'ignored_superseded': ignored, 'hard_invariants_ok': True}


def validate_cause_record(record, *, tracked=None):
    """Check the schema of a historical or active record, including its evidence descriptors."""
    if (not isinstance(record, dict) or type(record.get('version')) is not int or record['version'] != 1
            or not isinstance(record.get('groups'), list)):
        raise ValueError('Cause record requires version 1 and a groups list')
    for side in ('base_release_id', 'candidate_release_id'):
        _sha(record.get(side), f'Cause record {side}')
    _corrections(record, tracked)
    evidence_files = set()
    seen = set()
    for entry in record['groups']:
        if not isinstance(entry, dict) or not isinstance(entry.get('id'), str) or entry['id'].count('|') < 2:
            raise ValueError('Cause entry requires an id of file|group|cause')
        if entry['id'] in seen:
            raise ValueError(f'Duplicate cause entry: {entry["id"]}')
        seen.add(entry['id'])
        if type(entry.get('count')) is not int:
            raise ValueError(f'Cause entry count must be an integer: {entry["id"]}')
        if entry.get('disposition') not in ('explained', 'accepted_defect'):
            raise ValueError(f'Cause entry disposition must be explained or accepted_defect: {entry["id"]}')
        if not isinstance(entry.get('cause'), str) or not entry['cause'].strip():
            raise ValueError(f'Cause entry requires a stated cause: {entry["id"]}')
        _tickets(entry, entry['id'], tracked=tracked,
                 needed_by='An accepted defect' if entry['disposition'] == 'accepted_defect' else None)
        if entry['disposition'] == 'explained' and not entry.get('evidence'):
            # An explanation names what was read (raw lines, a query result) by pinned file.
            raise ValueError(f'An explained cause needs pinned evidence: {entry["id"]}')
        pins = entry.get('evidence', [])
        if not isinstance(pins, list):
            raise ValueError(f'Cause evidence must be a list of file pins: {entry["id"]}')
        for evidence in pins:
            if (not isinstance(evidence, dict) or not isinstance(evidence.get('path'), str)
                    or not evidence['path'] or type(evidence.get('size')) is not int or evidence['size'] < 0):
                raise ValueError(f'Cause evidence requires a path and byte size: {entry["id"]}')
            digest = _sha(evidence.get('sha256'), 'Cause evidence digest')
            evidence_files.add((evidence['path'], digest, evidence['size']))
    return sorted(evidence_files)


# ct-ud0b (owner decision 2026-11-02): nightly publication without a person when every
# difference is a new row traced to receipts the live release did not read. These are the
# only groups that can receive an automatic cause; anything else still needs a record.
AUTOMATIC_GROUPS = {('list.parquet', 'added rows'), ('detail.parquet', 'added rows'), ('links.parquet', 'added keys'),
                    ('urls.parquet', 'keys new'), ('urls.parquet', 'keys with more rows'),
                    ('sources.parquet', 'new URLs'), ('sources.parquet', 'member rows added'),
                    ('sources.parquet', 'same-URL rows added')}
# ct-9j3z: the url_state groups a capture night makes. url_state_proof checks each of their rows
# against the lines of receipts new to the release; any other url_state group still needs a record.
URL_STATE_COLUMNS = ('attempts', 'last_attempt', 'last_status', 'last_outcome', 'last_good_at', 'next_attempt_at',
                     'recheck_meeting_date', 'linked_from', 'capture_reason')
URL_STATE_GROUPS = {*(('changed ' + column, 'value differs on matched key') for column in URL_STATE_COLUMNS),
                    ('added URLs', ATTEMPTED_URLS), ('added URLs', QUEUED_URLS)}
RECORDING_ADD_GROUPS = {('recordings.parquet', 'added keys', 'empty event_ids; source not traced'),
                        ('recordings.parquet', 'added keys', 'empty event_ids; capture newly real')}
VERSION_KEY_ADD_GROUPS = {('list.parquet', 'changed version_keys', 'value differs on matched key'),
                          ('detail.parquet', 'changed version_keys', 'value differs on matched key')}
SHARED_ADDRESS_ADD_GROUPS = {('sources.parquet', 'documents changed for a shared key', 'the key now answers other documents'),
                             ('urls.parquet', 'documents changed for a shared key', 'the key now answers other documents')}
AUTOMATIC_CAUSE = "addition traced to receipts absent from the live release's receipt set (automatic, ct-ud0b)"
URL_STATE_CAUSE = ("every row is what the lines of receipts absent from the live release's receipt set imply "
                   "(automatic, ct-9j3z)")
# Unattended caps: where the proof shows where a value came from but not that it is right, one
# night may take at most so many such values; more waits for a person. Checked by `over_cap`.
# Documents: values of added rows have no live partner to compare with. Chosen from the two nights
# measured (ct-gc99): the one capture day in release 619db5f9e08e added 151, its week-old backlog
# 567 more (731 with recoveries). 250 passes the first with room and stops the second.
AUTOMATIC_ADDITION_CAP = 250
# Per-document and nightly total caps on link keys, source rows and lookup rows attached to added
# documents (ct-xyo9). Measured across the 442,109-document archive (max 7 link keys, 38 source
# rows, 45 lookup rows on one document; p99.9 = 4, 6, 7) and on 2026-11-10's 731 added documents
# (max 2, 2, 3 per document; 1.02, 0.98, 1.44 per document overall).
AUTOMATIC_LINK_KEYS_PER_DOCUMENT_CAP = 10
AUTOMATIC_ADDED_LINK_KEYS_CAP = 500
AUTOMATIC_ADDRESSES_PER_DOCUMENT_CAP = 50
AUTOMATIC_ADDED_ADDRESSES_CAP = 1000
# First schedules with a meeting date (ct-9j3z): an address fetched for the first time has no live
# meeting date to keep, so the band's date is taken as published. The scheduled capture is budgeted
# at 2,000 requests a night (repository variable ARCHIVE_CAPTURE_REQUEST_BUDGET, read by
# capture-archive.yml; 2,000 on 2026-11-10), so an ordinary night cannot make more than 2,000 first
# fetches, dated or not; a night above that is a catch-up or a hand run with a larger budget, and
# those get a person. Measured on the 2026-11-10 pair: at least 663 first schedules carried a date,
# 630 of them among the 1,132 first fetches of the one 2026-11-08 capture day. The two numbers are
# coupled by hand: if the capture budget is raised, this cap must be looked at again.
AUTOMATIC_FIRST_SCHEDULE_CAP = 2000


def over_cap(count, what, cap, scope='one unattended night may add'):
    """The one refusal for an unattended cap: empty while `count` is within `cap`."""
    return [f'automatic causes: {count} {what}, more than the {cap} {scope}'] if count > cap else []


def _raw_line_facts(line):
    """Body references and the request URL of one raw receipt line.

    The request is the line's own `requested_url`, at the top or in its `record`, as the capture
    mapping reads it first. A line whose only other URL is its redirect target therefore cannot
    stand for that target (review W2b). A line with no `requested_url` names no request: older
    shapes that carry the address elsewhere refuse rather than being matched loosely.
    """
    try:
        receipt = json.loads(line)
    except ValueError:
        return set(), None
    if not isinstance(receipt, dict):
        return set(), None
    entries = receipt.get('captures') or receipt.get('file_references')
    bodies = {entry['sha256'].lower() for entry in entries
              if isinstance(entry, dict) and isinstance(entry.get('sha256'), str)} if isinstance(entries, list) else set()
    record = receipt.get('record')
    request = receipt.get('requested_url')
    if not isinstance(request, str) and isinstance(record, dict):
        request = record.get('requested_url')
    return bodies, request if isinstance(request, str) else None


def new_recording_pages(recordings, new_receipts, *, export, trace, read_receipt, read_object, meetings=None):
    """For each requested video, find linking pages whose full body first arrived in a new receipt.

    The model keeps (extracted video key, page SHA-256) pairs. Use the prefix only to
    find captures, then check the full digest and its exact raw receipt line. A page
    already held before this night cannot explain a new recording. Check its HTML against the
    claimed key. For linked additions, also read the event identity on that page. `recordings`
    maps each requested video key to its claimed events. Read each receipt once.
    """
    links = _recording_page_bodies(recordings, export)
    lines = trace({body[:16] for body in links}) if links else []
    return _prove_recording_pages(recordings, links, lines, new_receipts, read_receipt, read_object, meetings)


def _recording_page_bodies(recordings, export):
    from collections import defaultdict
    path = export.path
    export.require(path)
    links = defaultdict(set)
    for row in pq.read_table(path, columns=['extracted_key', 'page_body'],
                             filters=[('extracted_key', 'in', sorted(recordings))]).to_pylist():
        body = row['page_body']
        if isinstance(body, str) and DIGEST.fullmatch(body):
            links[body].add(row['extracted_key'])
    export.require(path)
    return links


RECEIPT_FETCH_WORKERS = 16


def _read_receipt_selected_lines(read_receipt, key, wanted_lines, *, errors='strict'):
    """Fetch and gunzip one raw receipt, keeping only requested 1-based line numbers."""
    selected = {}
    if not wanted_lines:
        return selected
    max_line = max(wanted_lines)
    with gzip.open(BytesIO(read_receipt(key)), 'rt', encoding='utf-8', errors=errors) as stream:
        for number, line in enumerate(stream, 1):
            if number in wanted_lines:
                selected[number] = line.rstrip('\r\n')
                if number >= max_line:
                    break
            elif number > max_line:
                break
    return selected


def _fetch_receipt_lines(read_receipt, wanted_lines_by_key, *, max_workers=RECEIPT_FETCH_WORKERS, errors='strict'):
    """Fetch selected lines from raw receipts in parallel with a bounded worker pool."""
    items = [(key, {n for n in lines if isinstance(n, int) and n >= 1})
             for key, lines in sorted(wanted_lines_by_key.items())]
    if not items:
        return {}
    if len(items) == 1 or max_workers <= 1:
        return {key: _read_receipt_selected_lines(read_receipt, key, lines, errors=errors)
                for key, lines in items}
    workers = min(max_workers, len(items))
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_read_receipt_selected_lines, read_receipt, key, lines, errors=errors): key
                   for key, lines in items}
        for future in as_completed(futures):
            out[futures[future]] = future.result()
    return out


def _prove_recording_pages(recordings, links, lines, new_receipts, read_receipt, read_object, meetings=None):
    from collections import defaultdict
    from viewer_publication.recording_pages import captured_body, meeting_calendar, recording_page_events
    old = {row['sha'] for row in lines if row['receipt_key'] not in new_receipts}
    by_receipt = defaultdict(lambda: defaultdict(set))
    for row in lines:
        body = row['sha']
        if body in links and body not in old and row['receipt_key'] in new_receipts:
            by_receipt[row['receipt_key']][row['receipt_line']].add(body)
    proven = defaultdict(dict)
    event_keys = {video for video, events in recordings.items() if events}
    calendar = meeting_calendar(meetings) if event_keys else {}
    parsed = {}
    fetched = _fetch_receipt_lines(read_receipt, {key: set(wanted) for key, wanted in by_receipt.items()})
    for key, wanted in sorted(by_receipt.items()):
        for number, line in sorted(fetched.get(key, {}).items()):
            if number not in wanted:
                continue
            receipt = json.loads(line)
            if not isinstance(receipt, dict):
                continue
            record = receipt if 'mode' in receipt else receipt.get('record')
            if (not isinstance(record, dict) or record.get('mode') != 'fetch' or record.get('http_status') != 200
                    or record.get('outcome') not in ('stored', 'unchanged')):
                continue
            for capture in receipt.get('captures') or ():
                if not isinstance(capture, dict):
                    continue
                body = capture.get('sha256')
                if body in wanted[number] and capture.get('complete') is True and capture.get('sniffed_format') == 'html':
                    url = record.get('url') or record.get('requested_url') or ''
                    if (body, url) not in parsed:
                        parsed[body, url] = recording_page_events(captured_body(capture, read_object), url,
                            calendar, links[body] & event_keys, links[body] - event_keys)
                    for video, events in parsed[body, url].items():
                        proven[video].setdefault(body, dict(receipt_key=key, receipt_line=number, event_ids=events))
    return proven


def _captures_source(captures):
    return captures['path'] if captures.get('kind') == 'parquet' else {k: v for k, v in captures.items() if k != 'kind'}


def _epoch_us(moment):
    """Microseconds since the epoch, as the engine's `arrow_cast(<timestamp>,'Int64')` gives a lake time."""
    return ((moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)) - EPOCH) // timedelta(microseconds=1)


_HOUSE_XML_EVENT_PATTERNS = (
    re.compile(r'(?i)^https?://docs[.]house[.]gov/meetings/[^/?#]+/[^/?#]+/[0-9]{8}/(?:hhrg|hmkp|hmtg)?([0-9]+)(?:/|$|[?#])'),
    re.compile(r'(?i)[?&]eventid=([0-9]+)(?=$|[^0-9])'),
)
_YOUTUBE_CACHE_PATH = re.compile(r'/(youtube/youtube_[0-9]+[.]json)$')


def _publisher_recording_reasons(base_dir, candidate_dir, lines, new_receipts, read_object):
    """Check each newly linked recording against the captured Congress.gov meeting that lists it."""
    from viewer_publication.recording_pages import captured_body, publisher_video_keys
    from viewer_publication.release_comparison import Diff
    d = Diff(Path(base_dir), Path(candidate_dir))
    claims = d.rows("""WITH added AS (
        SELECT video_key, unnest(event_ids) AS event_id FROM candidate_recordings
        ANTI JOIN base_recordings USING(video_key))
        SELECT a.event_id, list(DISTINCT a.video_key ORDER BY a.video_key), m.congress_gov_detail_observation.successful_read
        FROM added a LEFT JOIN candidate_meetings m USING(event_id) GROUP BY ALL ORDER BY a.event_id""")
    reasons = []
    for event, videos, read in claims:
        listed = set()
        line = lines.get((read['receipt_key'], read['receipt_line'], read['capture_index'])) if read else None
        endpoint = rf'https://api\.congress\.gov/v3/committee-meeting/[0-9]+/(house|senate|joint)/{event}/?(?:\?[^#]*)?'
        if (line and line['receipt_key'] in new_receipts and line['successful_fetch'] and read_object is not None
                and line['sha'] == read['body_sha256'] and re.fullmatch(endpoint, line['source_url'] or '', re.I)):
            body = captured_body(dict(sha256=line['sha'], stored_suffix=line['stored_suffix']), read_object)
            listed = publisher_video_keys(body, event)
        missing = sorted(set(videos) - listed)
        if missing:
            reasons.append(f'automatic causes: added recordings lack a captured Congress.gov listing for event {event}: {missing}')
    return reasons


def cited_files_are_new(base_dir, candidate_dir, *, engine, captures, held, work, updated_events=(),
                        candidate_receipt_keys=None, check_added_recordings=False, read_object=None):
    """Reasons a re-fetch-only change cannot pass without a person (ct-syp1, ct-uywf, ct-rhqw); empty when it can.

    The comparison shows only that the candidate is consistent with itself. Here every body the
    candidate cites for the first time (`release_comparison.new_citations`: cache files, witness
    records, meeting detail bodies) is looked up in `captures` (the candidate build's pinned lake
    input, written by ingest rather than the archive model; raw receipts are not read here): it
    must be the SHA-256 of a captured body, and every receipt holding that body must be absent from
    the live release's receipt set. Newly cited video/channel cache hashes (`new_video_citations`)
    must also be `pipeline-data` YouTube cache JSON captures, and each moved channel must stay on
    the same `youtube/youtube_NN.json` cache path as its live hash (ct-xyo9). So a made-up hash, a
    non-cache body, two new channel files swapped, and a body the live release could already have
    cited all refuse. Every detail read a meeting names for the first time
    (`release_comparison.new_reads`) must be a capture line at that receipt, line and capture
    index, in a receipt outside the live set, requesting the read's address, holding its body (a
    byte-identical re-fetch names an old body in a new line) and fetched at the read's time. The
    comparison requires that time later than the live read's, so the capture line is too. So a
    made-up read, a read the live release already held and a read dated other than its line refuse.
    When `updated_events` names Congress.gov meeting updates, the same job checks that no new
    receipt delivered a new House meeting XML body for an updated meeting (a null-status,
    unchanged-stamp House XML leaves no trace in `meetings.parquet`, yet leads title, date and
    videos). One engine job; the evidence file lists each hash's receipts and each read's line.
    For recording additions attributed to that read, verify the listed video and event in the
    captured Congress.gov body. Other meeting values rely on the comparison and capture trace.
    """
    from congress_api.lake.tables import table_input
    from congress_api.retention.provenance import run_job
    from viewer_publication.release_comparison import new_citations, new_reads, new_video_citations
    cited, reads = new_citations(base_dir, candidate_dir), new_reads(base_dir, candidate_dir)
    if not cited and not reads:
        return ['automatic causes: citations moved, but the candidate cites no file or read the live release does not']
    video_shas, channel_pairs = new_video_citations(base_dir, candidate_dir)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    cited_hex = [s for s in cited if re.fullmatch('[0-9a-f]{64}', s)]
    pq.write_table(pa.table({'sha': pa.array(cited_hex, pa.string()),
                             'sha_bin': pa.array([bytes.fromhex(s) for s in cited_hex], pa.binary(32))}),
                   work / 'cited-files.parquet')
    pq.write_table(pa.table({f: pa.array([r[f] for r in reads], t) for f, t in
                             (('receipt_key', pa.string()), ('receipt_line', pa.int32()), ('capture_index', pa.int32()))}),
                   work / 'cited-reads.parquet')
    inputs = [table_input('captures', _captures_source(captures)),
              dict(name='cited_files', kind='parquet', path=str(work / 'cited-files.parquet')),
              dict(name='cited_reads', kind='parquet', path=str(work / 'cited-reads.parquet'))]
    steps = []
    recording_fields = ''
    if check_added_recordings:
        has_suffix = captures.get('kind') != 'parquet' or 'stored_suffix' in pq.read_schema(captures['path']).names
        suffix = 'c.stored_suffix' if has_suffix else "'.gz'"
        recording_fields = (f", {suffix} AS stored_suffix, coalesce(c.url,c.requested_url) AS source_url, "
                            "c.mode='fetch' AND c.complete AND c.http_status=200 "
                            "AND c.outcome IN ('stored','unchanged') AS successful_fetch")
    queries = [dict(name='files', sql="""SELECT DISTINCT k.sha,c.receipt_key FROM cited_files k
            JOIN captures c ON c.sha256=k.sha_bin ORDER BY 1,2"""),
               dict(name='reads', sql=f"""SELECT k.receipt_key,k.receipt_line,k.capture_index,lower(encode(c.sha256,'hex')) AS sha,
            c.requested_url,arrow_cast(c.retrieved_at,'Int64') AS t {recording_fields} FROM cited_reads k JOIN captures c ON c.receipt_key=k.receipt_key AND c.receipt_line=k.receipt_line
            AND c.capture_index=k.capture_index ORDER BY 1,2,3""")]
    video_check_hex = sorted({s for s in (*video_shas, *(o for o, _ in channel_pairs), *(n for _, n in channel_pairs))
                              if re.fullmatch('[0-9a-f]{64}', s)})
    if video_check_hex:
        pq.write_table(pa.table({'sha': pa.array(video_check_hex, pa.string()),
                                 'sha_bin': pa.array([bytes.fromhex(s) for s in video_check_hex], pa.binary(32))}),
                       work / 'video-check-files.parquet')
        inputs.append(dict(name='video_check_files', kind='parquet', path=str(work / 'video-check-files.parquet')))
        has_url = captures.get('kind') != 'parquet' or 'url' in pq.read_schema(captures['path']).names
        yt_addr = "coalesce(c.url,c.requested_url,'')" if has_url else "coalesce(c.requested_url,'')"
        queries.append(dict(name='video_cache', sql=f"""SELECT DISTINCT v.sha,{yt_addr} AS addr
            FROM video_check_files v JOIN captures c ON c.sha256=v.sha_bin
            WHERE c.family='pipeline-data' AND c.mode='fetch' AND c.complete AND c.outcome IN ('stored','unchanged')
            ORDER BY 1,2"""))
    if updated_events:
        pq.write_table(pa.table({'receipt_key': pa.array(sorted(held), pa.string())}), work / 'held-receipts.parquet')
        inputs.append(dict(name='held_receipts', kind='parquet', path=str(work / 'held-receipts.parquet')))
        addr = "lower(coalesce(c.url,c.requested_url,c.context_url,''))"
        has_sniffed = captures.get('kind') != 'parquet' or 'sniffed_format' in pq.read_schema(captures['path']).names
        xml_fmt = f"({addr} LIKE '%.xml%' OR c.sniffed_format='xml')" if has_sniffed else f"{addr} LIKE '%.xml%'"
        hx_pred = f"""c.mode='fetch' AND c.complete AND c.outcome IN ('stored','unchanged')
              AND c.http_status BETWEEN 200 AND 299 AND c.sha256 IS NOT NULL
              AND coalesce(c.family,'')<>'house/witness-xml' AND {addr} NOT LIKE '%wlist%'
              AND (c.family IN ('house/meeting-xml','house/Committees')
                   OR ({addr} LIKE '%docs.house.gov%' AND {xml_fmt}))"""
        if candidate_receipt_keys is not None:
            pq.write_table(pa.table({'receipt_key': pa.array(sorted(set(candidate_receipt_keys) - held), pa.string())}),
                           work / 'new-receipts.parquet')
            inputs.append(dict(name='new_receipts', kind='parquet', path=str(work / 'new-receipts.parquet')))
            new_from = 'FROM new_receipts nr JOIN captures c ON c.receipt_key=nr.receipt_key WHERE'
        else:
            new_from = 'FROM held_receipts hr RIGHT JOIN captures c ON c.receipt_key=hr.receipt_key WHERE hr.receipt_key IS NULL AND'
        steps += [
            dict(name='new_hx', materialize=True,
                 sql=f'SELECT DISTINCT c.sha256,c.receipt_key,{addr} AS addr {new_from} {hx_pred}'),
            dict(name='new_hx_shas', materialize=True, sql='SELECT DISTINCT sha256 FROM new_hx'),
            dict(name='live_hx', materialize=True,
                 sql=f'SELECT DISTINCT s.sha256 FROM new_hx_shas s JOIN captures c ON c.sha256=s.sha256 '
                     f'JOIN held_receipts hr ON hr.receipt_key=c.receipt_key WHERE {hx_pred}')]
        queries.append(dict(name='house_xml', sql="""SELECT lower(encode(n.sha256,'hex')) AS sha,n.receipt_key,n.addr
            FROM new_hx n LEFT JOIN live_hx l ON l.sha256=n.sha256 WHERE l.sha256 IS NULL ORDER BY 1,2,3"""))
    found = run_job(work / 'citations', engine, inputs=inputs, steps=steps, outputs=[], queries=queries)
    receipts = {}
    for row in found['files']:
        receipts.setdefault(row['sha'], []).append(row['receipt_key'])
    video_paths = {}
    for row in found.get('video_cache', ()):
        m = _YOUTUBE_CACHE_PATH.search(row['addr'] or '')
        if m:
            video_paths.setdefault(row['sha'], set()).add(m.group(1))
    reasons = []
    for sha in cited:
        if sha not in receipts:
            reasons.append(f'automatic causes: cited file {sha[:16]} is not a body in the capture table')
        for key in receipts.get(sha, []):
            if key in held:
                reasons.append(f'automatic causes: cited file {sha[:16]} was already read by the live release ({key})')
    for sha in video_shas:
        if sha in receipts and not video_paths.get(sha):
            reasons.append(f'automatic causes: cited video cache file {sha[:16]} has no pipeline-data YouTube cache capture')
    for old_sha, new_sha in channel_pairs:
        if video_paths.get(new_sha) and not (video_paths.get(old_sha, set()) & video_paths[new_sha]):
            reasons.append(
                f'automatic causes: cited video cache file {new_sha[:16]} is not from the same channel cache path as {old_sha[:16]}')
    lines = {(r['receipt_key'], r['receipt_line'], r['capture_index']): r for r in found['reads']}
    for read in reads:
        where = f"{read['receipt_key']}:{read['receipt_line']}:{read['capture_index']}"
        line = lines.get((read['receipt_key'], read['receipt_line'], read['capture_index']))
        body = (read['body_sha256'] or '').lower() or None
        if read['receipt_key'] in held:
            reasons.append(f'automatic causes: read {where} is in a receipt the live release read')
        if line is None:
            reasons.append(f'automatic causes: read {where} is not a line in the capture table')
        elif line['sha'] != body:
            reasons.append(f"automatic causes: read {where} holds body {str(line['sha'])[:16]}, not {str(body)[:16]}")
        elif line['requested_url'] != read['source_url']:
            reasons.append(f"automatic causes: read {where} requested {line['requested_url']}, not {read['source_url']}")
        elif read['retrieved_at'] is None or line['t'] != _epoch_us(read['retrieved_at']):
            reasons.append(f"automatic causes: read {where} is dated {read['retrieved_at']}, not its capture line's time")
    if found.get('house_xml'):
        updated_set = {int(e) for e in updated_events}
        meetings_path = Path(candidate_dir) / 'meetings.parquet'
        non_senate_update = True
        if meetings_path.exists():
            schema_names = set(pq.read_schema(meetings_path).names)
            cols = [c for c in ('event_id', 'chamber', 'congress_gov_detail_observation') if c in schema_names]
            mrows = [r for r in pq.read_table(meetings_path, columns=cols).to_pylist() if r.get('event_id') in updated_set]
            non_senate_update = any(
                (r.get('chamber') or '').lower() != 'senate' if 'chamber' in schema_names
                else '/senate/' not in (((r.get('congress_gov_detail_observation') or {}).get('successful_read') or {}).get('source_url') or '').lower()
                for r in mrows)
        for row in found['house_xml']:
            addr_val = row['addr'] or ''
            ids_in_url = {int(m) for pat in _HOUSE_XML_EVENT_PATTERNS for m in pat.findall(addr_val)}
            if (ids_in_url & updated_set) or (not ids_in_url and non_senate_update):
                reasons.append(
                    f"automatic causes: new House XML body {row['sha'][:16]} ({row['receipt_key']}) accompanies an updated meeting")
    if check_added_recordings and not reasons:
        reasons += _publisher_recording_reasons(base_dir, candidate_dir, lines, set(candidate_receipt_keys or ()) - held, read_object)
    (work / 'citation-trace.json').write_text(json.dumps(dict(live_receipts=len(held), files=receipts, reads=found['reads']),
                                                          indent=1, default=str) + '\n')
    return reasons


def _url_state_rules(*, has_capture_reason=False, has_qual_proof=False):
    """SQL giving one reason for a url_state row the new lines do not imply, NULL when they do.

    Aliases: b (live row), c (candidate row), u (`url_pairs`, carrying `date_moved` for addresses
    whose meeting date a Congress.gov update moved), p (the address's new lines: n, and `good`, the
    time of its newest line the model's own good-fetch steps call good), x (its newest new line,
    and the interval the model's own band steps give it with the candidate's published meeting
    date), r (its newest live line and interval under the candidate's published meeting date, for
    `date_moved` rows with no later new line), q (verified body qualification state for addresses
    whose `capture_reason` moved). Times compare as epoch microseconds. Every
    condition is written to be true or false, never NULL, so a missing value cannot pass a rule.
    """
    n = 'coalesce(p.n,0)'
    # Not here: a change to any other column, or a removed address. Each makes a comparison group
    # that automatic_causes refuses before this proof runs, so a rule for them could never fire.
    schedule = ('last_attempt', 'last_status', 'last_outcome', 'last_good_at', 'next_attempt_at', 'recheck_meeting_date')
    later = '(x.t IS NOT NULL AND (b.last_attempt IS NULL OR x.t>epoch_us(b.last_attempt)))'
    newest = ('epoch_us(c.last_attempt) IS NOT DISTINCT FROM x.t AND c.last_status IS NOT DISTINCT FROM x.s '
              'AND c.last_outcome IS NOT DISTINCT FROM x.o')
    band = ('x.interval_seconds IS NOT NULL AND epoch_us(c.next_attempt_at) IS NOT DISTINCT FROM '
            'x.t+x.interval_seconds*1000000')
    recheck_band = ('r.interval_seconds IS NOT NULL AND r.t IS NOT DISTINCT FROM epoch_us(b.last_attempt) '
                    'AND epoch_us(c.next_attempt_at) IS NOT DISTINCT FROM r.t+r.interval_seconds*1000000')
    # last_good_at as url-state.sql folds it: the later of the live value and the newest good line.
    good = ('epoch_us(c.last_good_at) IS NOT DISTINCT FROM CASE WHEN p.good IS NULL THEN epoch_us(b.last_good_at) '
            'ELSE greatest(p.good,coalesce(epoch_us(b.last_good_at),p.good)) END')
    has_pages = 'coalesce(len(c.linked_from),0)>0'
    wrong_band = 'next_attempt_at is not last_attempt plus the band of its published meeting date'
    # The band's date is anchored to the live release only where the live release had scheduled the
    # address (unless a Congress.gov meeting update moved that meeting's date); a first schedule has
    # no live value to keep.
    date = ('recheck_meeting_date changed on an address the live release had scheduled',
            'b.attempts>0 AND c.recheck_meeting_date IS DISTINCT FROM b.recheck_meeting_date AND NOT u.date_moved')
    pages = ('a page that linked a queued address is gone', 'NOT coalesce(list_has_all(c.linked_from,b.linked_from),false)')
    reason_moved = 'b.capture_reason IS DISTINCT FROM c.capture_reason' if has_capture_reason else 'false'
    if has_capture_reason and has_qual_proof:
        # Clearing body_not_qualified requires positive evidence (new_body_qualified IS TRUE and p.good IS NOT NULL)
        # from a new body-bearing capture line; a NULL lookup, held body, or body-less 304 never clears it (ct-zohj review 7c).
        qual_reason_ok = ("b.capture_disposition IS NOT DISTINCT FROM 'eligible' "
                          "AND c.capture_disposition IS NOT DISTINCT FROM 'eligible' "
                          "AND b.capture_reason IN ('no_satisfying_recovery','body_not_qualified') "
                          "AND c.capture_reason IN ('no_satisfying_recovery','body_not_qualified') "
                          "AND ((c.capture_reason='body_not_qualified' AND q.url_qualified IS FALSE) "
                          f"OR (c.capture_reason='no_satisfying_recovery' AND {n}>0 AND {later} "
                          "AND p.good IS NOT NULL AND coalesce(q.new_body_qualified,false)))")
        qual_settled = f"({reason_moved} AND {qual_reason_ok} AND c.capture_reason='body_not_qualified')"
        added_reason_ok = ("(c.capture_disposition='excluded' AND c.capture_reason='scope_exclusion') "
                           "OR (c.capture_disposition='eligible' AND "
                           "((c.capture_reason='no_satisfying_recovery' AND q.url_qualified IS NOT FALSE) "
                           "OR (c.capture_reason='body_not_qualified' AND q.url_qualified IS FALSE)))")
    elif has_capture_reason:
        qual_reason_ok = 'false'
        qual_settled = 'false'
        added_reason_ok = ("(c.capture_disposition='excluded' AND c.capture_reason='scope_exclusion') "
                           "OR (c.capture_disposition='eligible' AND c.capture_reason='no_satisfying_recovery')")
    else:
        qual_reason_ok = 'false'
        qual_settled = 'false'
        added_reason_ok = 'true'
    fetched = [
        ('changed with no new line', f'{n}=0 AND NOT u.date_moved AND NOT ({qual_settled})'),
        ('attempts are not the live count plus the new lines', f'c.attempts IS DISTINCT FROM b.attempts+{n}'),
        ('the newest new line has no time', f'{n}>0 AND x.t IS NULL'),
        ('the newest new line ties the live last_attempt', f'{n}>0 AND b.last_attempt IS NOT NULL AND x.t=epoch_us(b.last_attempt)'),
        ('last_attempt, last_status or last_outcome is not the newest new line', f'{n}>0 AND {later} AND NOT ({newest})'),
        ('the latest attempt moved without a later new line', f"""{n}>0 AND NOT {later} AND (c.last_attempt IS DISTINCT FROM b.last_attempt
            OR c.last_status IS DISTINCT FROM b.last_status OR c.last_outcome IS DISTINCT FROM b.last_outcome
            OR (NOT u.date_moved AND c.next_attempt_at IS DISTINCT FROM b.next_attempt_at))"""),
        ('the latest attempt moved without a new line', f"""{n}=0 AND (c.last_attempt IS DISTINCT FROM b.last_attempt
            OR c.last_status IS DISTINCT FROM b.last_status OR c.last_outcome IS DISTINCT FROM b.last_outcome
            OR (NOT u.date_moved AND c.next_attempt_at IS DISTINCT FROM b.next_attempt_at))"""),
        ('last_good_at is not the later of the live value and the newest good new line', f'NOT ({good})'),
        date,
        ('capture_reason is not implied by verified body qualifications', f'{reason_moved} AND NOT ({qual_reason_ok})'),
        ('an address with attempts names linking pages', has_pages),
        (wrong_band, f'({n}>0 AND {later} AND NOT ({band})) OR (u.date_moved AND NOT ({n}>0 AND {later}) AND NOT ({recheck_band}))')]
    added = [
        ('attempts are not its new lines', f'c.attempts IS DISTINCT FROM {n}'),
        ('the newest new line has no time', 'x.t IS NULL'),
        ('last_attempt, last_status or last_outcome is not the newest new line', f'NOT ({newest})'),
        ('last_good_at is not the newest good new line', 'epoch_us(c.last_good_at) IS DISTINCT FROM p.good'),
        *(
            [('capture_reason is not implied by verified body qualifications', f'NOT ({added_reason_ok})')]
            if has_capture_reason else []
        ),
        ('an address with attempts names linking pages', has_pages),
        (wrong_band, f'NOT ({band})')]
    queued = [('a queued address has new lines', f'{n}>0'),
              ('a queued address carries a schedule', ' OR '.join(f'c.{column} IS NOT NULL' for column in schedule))]
    added_queued = [*queued, ('a queued address names no linking page', f'NOT {has_pages}')]
    if has_capture_reason:
        added_queued.append(('capture_reason is not implied by verified body qualifications',
                             "NOT (c.capture_disposition='eligible' AND c.capture_reason='no_satisfying_recovery')"))
    queued_live = [*queued, pages]
    if has_capture_reason:
        queued_live.append(('capture_reason changed on a queued address', reason_moved))

    def first(rules):
        return 'CASE ' + ' '.join(f"WHEN {condition} THEN '{reason}'" for reason, condition in rules) + ' END'
    return f"""CASE WHEN c.attempts IS NULL OR c.attempts<0 THEN 'invalid attempt count'
        WHEN b.requested_url IS NULL AND c.attempts>0 THEN {first(added)}
        WHEN b.requested_url IS NULL THEN {first(added_queued)}
        WHEN b.attempts=0 AND c.attempts=0 THEN {first(queued_live)}
        ELSE {first(fetched)} END"""


# The capture columns the gate's one engine job reads: the model's fold, good-fetch and band steps
# (url_state_lines, good-archive-containers.sql, good-fetches.sql, url_state_good_lines) and the
# body trace. The capture input is scanned once, for these only (17 of its 42 columns); a night
# with no url_state proof reads the trace's three.
CAPTURE_COLUMNS = ('receipt_key', 'receipt_line', 'capture_index', 'mode', 'outcome', 'family', 'requested_url',
                   'context_url', 'member_path', 'attempt', 'http_status', 'complete', 'fetch_http_status',
                   'fetch_outcome', 'retrieved_at', 'sha256', 'expansion')
TRACE_COLUMNS = ('receipt_key', 'receipt_line', 'sha256')


def _recheck_step(step):
    sql = step['sql']
    for old in ('captures', 'url_state_lines', 'url_state_latest', 'url_state_ages', 'url_state_interval_candidates'):
        sql = re.sub(rf'\b{old}\b', f'recheck_{old}', sql)
    return dict(step, name=f"recheck_{step['name']}", sql=sql)


def _qual_step(step):
    sql = step['sql']
    for old in ('captures', 'url_state_qualified_urls', 'url_state_latest_qualification'):
        sql = re.sub(rf'\b{old}\b', f'qual_{old}', sql)
    return dict(step, name=f"qual_{step['name']}", sql=sql)


QUAL_STATES_SQL = """WITH new_latest AS (
    SELECT requested_url FROM (
      SELECT c.requested_url,c.new_line,
        row_number() OVER(PARTITION BY c.requested_url ORDER BY
          c.retrieved_at DESC NULLS LAST,c.receipt_key DESC,c.receipt_line DESC,c.capture_index ASC) AS rn
      FROM qual_url_state_qualified_urls qu JOIN qual_captures c ON qu.requested_url=c.requested_url
      WHERE c.mode='fetch' AND c.complete AND coalesce(c.attempt,0)=0
        AND c.member_path IS NULL AND c.sha256 IS NOT NULL
        AND coalesce(c.fetch_outcome,c.outcome) IN ('stored','unchanged')
        AND (CASE WHEN c.fetch_outcome IS NOT NULL THEN c.fetch_http_status ELSE c.http_status END) BETWEEN 200 AND 299
    ) WHERE rn=1 AND new_line)
    SELECT q.requested_url,q.url_qualified,
      (nl.requested_url IS NOT NULL AND q.url_qualified IS TRUE) AS new_body_qualified
    FROM qual_url_state_latest_qualification q
    LEFT JOIN new_latest nl ON nl.requested_url=q.requested_url"""


def capture_job(work, engine, captures, *, keys, new_receipts=(), held_receipts=(), recheck_urls=(),
                qual_urls=(), qualification_files=(), candidate_state=None):
    """One engine job and one scan of the capture input, for the trace and the url_state proof.

    The scan keeps only CAPTURE_COLUMNS (TRACE_COLUMNS with no url_state part) of the rows in `new_receipts` or holding a body whose first
    16 hex digits are in `keys` (plus live captures of `recheck_urls` when a Congress.gov update
    moved their meeting date, and captures of `qual_urls` when `capture_reason` moved); the small sides are hash-built and the capture input is probed
    once. Returns `trace`: the receipt lines of every traced body, in every receipt (a body the
    live release also read must show), and, given `candidate_state` (the candidate's url_state
    file), `lines` and `newest` from the model's own steps over the new receipts' captures (and
    `rechecked` over live captures of `recheck_urls`, `qual_states` over `qual_urls`).
    """
    from congress_api.lake.tables import table_input
    from congress_api.retention.provenance import run_job
    from viewer_publication.archive_model import evidence_steps, registry_inputs, source_steps
    from viewer_publication.archive_url_state import url_state_steps
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({'new_key': pa.array(sorted(set(new_receipts)), pa.string())}), work / 'new-receipts.parquet')
    pq.write_table(pa.table({'prefix': pa.array(sorted(set(keys)), pa.string())}), work / 'traced-keys.parquet')
    inputs = [table_input('lake_captures', _captures_source(captures)),
              dict(name='new_receipts', kind='parquet', path=str(work / 'new-receipts.parquet')),
              dict(name='traced_keys', kind='parquet', path=str(work / 'traced-keys.parquet'))]
    columns = CAPTURE_COLUMNS if candidate_state is not None else TRACE_COLUMNS
    live_recheck = bool(candidate_state is not None and recheck_urls)
    qual_check = bool(candidate_state is not None and qual_urls and qualification_files)
    select_cols = ','.join('c.' + c for c in columns)
    if qual_check:
        cap_cols = set(pq.read_schema(captures['path']).names) if captures.get('kind') == 'parquet' else {'url', 'media_type'}
        url_sel = 'c.url' if 'url' in cap_cols else 'cast(NULL AS VARCHAR) AS url'
        media_sel = 'c.media_type' if 'media_type' in cap_cols else 'cast(NULL AS VARCHAR) AS media_type'
        select_cols = f'{select_cols},{url_sel},{media_sel}'
    from_expr = '(traced_keys k RIGHT JOIN (new_receipts n RIGHT JOIN lake_captures c ON c.receipt_key=n.new_key) ON k.prefix=substr(lower(encode(c.sha256,\'hex\')),1,16))'
    extra_selects = ['n.new_key IS NOT NULL AS new_line', 'k.prefix']
    where_terms = ['n.new_key IS NOT NULL', 'k.prefix IS NOT NULL']
    need_held = live_recheck or qual_check
    if need_held:
        pq.write_table(pa.table({'held_key': pa.array(sorted(set(held_receipts)), pa.string())}), work / 'held-receipts.parquet')
        inputs.append(dict(name='held_receipts', kind='parquet', path=str(work / 'held-receipts.parquet')))
        from_expr = f'(held_receipts h RIGHT JOIN {from_expr} ON c.receipt_key=h.held_key)'
    if live_recheck:
        pq.write_table(pa.table({'recheck_url': pa.array(sorted(set(recheck_urls)), pa.string())}), work / 'recheck-urls.parquet')
        inputs.append(dict(name='recheck_urls', kind='parquet', path=str(work / 'recheck-urls.parquet')))
        from_expr = f'(recheck_urls r RIGHT JOIN {from_expr} ON c.requested_url=r.recheck_url)'
        extra_selects.append('(h.held_key IS NOT NULL AND r.recheck_url IS NOT NULL) AS live_recheck')
        where_terms.append('(h.held_key IS NOT NULL AND r.recheck_url IS NOT NULL)')
    if qual_check:
        pq.write_table(pa.table({'qual_url': pa.array(sorted(set(qual_urls)), pa.string())}), work / 'qual-urls.parquet')
        inputs.append(dict(name='qual_urls', kind='parquet', path=str(work / 'qual-urls.parquet')))
        from_expr = f'(qual_urls q RIGHT JOIN {from_expr} ON c.requested_url=q.qual_url)'
        extra_selects.append('(q.qual_url IS NOT NULL AND (n.new_key IS NOT NULL OR h.held_key IS NOT NULL)) AS qual_row')
        where_terms.append('(q.qual_url IS NOT NULL AND (n.new_key IS NOT NULL OR h.held_key IS NOT NULL))')
    scan_sql = f"SELECT {select_cols},{','.join(extra_selects)} FROM {from_expr} WHERE {' OR '.join(where_terms)}"
    steps = [dict(name='capture_rows', materialize=True, sql=scan_sql)]
    queries = [dict(name='trace', sql="""SELECT DISTINCT prefix,receipt_key,receipt_line,lower(encode(sha256,'hex')) AS sha
        FROM capture_rows WHERE prefix IS NOT NULL ORDER BY 1,2,3""")]
    if candidate_state is not None:
        # The model's own steps, by name: the fold, the good-fetch predicate and the band.
        model = {step['name']: step for step in [*evidence_steps(), *source_steps(), *url_state_steps()]}
        inputs += [dict(name='candidate_url_state', kind='parquet', path=str(Path(candidate_state).resolve())),
                   next(item for item in registry_inputs(work / 'registries') if item['name'] == 'recheck_intervals')]
        steps += [dict(name='captures', materialize=True, sql=f"SELECT {','.join(CAPTURE_COLUMNS)} FROM capture_rows WHERE new_line"),
                  dict(name='capture_evidence', sql='SELECT * FROM captures'),
                  *(model[name] for name in ('good_archive_containers', 'good_fetches', 'good_fetch_contexts',
                                             'url_state_lines', 'url_state_good_lines', 'url_state_latest')),
                  dict(name='url_state_meeting_dates', sql="""SELECT requested_url,recheck_meeting_date AS meeting_date
                      FROM candidate_url_state WHERE recheck_meeting_date IS NOT NULL""", materialize=True),
                  model['url_state_ages'], model['url_state_interval_candidates'], model['url_state_intervals']]
        queries += [
            dict(name='lines', sql="""SELECT l.receipt_key,l.receipt_line,l.requested_url,arrow_cast(l.retrieved_at,'Int64') AS t,
                g.receipt_key IS NOT NULL AS good FROM url_state_lines l LEFT JOIN url_state_good_lines g
                ON g.receipt_key=l.receipt_key AND g.receipt_line=l.receipt_line AND g.requested_url=l.requested_url ORDER BY 1,2,3"""),
            dict(name='newest', sql="""SELECT x.requested_url,arrow_cast(x.retrieved_at,'Int64') AS t,
                cast(x.http_status AS INT) AS s,x.outcome AS o,i.interval_seconds
                FROM url_state_latest x LEFT JOIN url_state_intervals i ON i.requested_url=x.requested_url""")]
        if live_recheck:
            steps += [dict(name='recheck_captures', materialize=True,
                           sql=f"SELECT {','.join(CAPTURE_COLUMNS)} FROM capture_rows WHERE live_recheck"),
                      *(_recheck_step(model[name]) for name in (
                          'url_state_lines', 'url_state_latest', 'url_state_ages',
                          'url_state_interval_candidates', 'url_state_intervals'))]
            queries.append(dict(name='rechecked', sql="""SELECT x.requested_url,arrow_cast(x.retrieved_at,'Int64') AS t,
                i.interval_seconds FROM recheck_url_state_latest x
                LEFT JOIN recheck_url_state_intervals i ON i.requested_url=x.requested_url"""))
        if qual_check:
            from congress_api.retention.qualification_facts import model_qualification_input
            qual_input, qual_step = model_qualification_input(qualification_files, work / 'qualifications')
            inputs.append(qual_input)
            qual_model = {step['name']: step for step in url_state_steps(
                recovery_policy={'acceptance_policy': 'recovery-identity-v1'}, include_qualifications=True)}
            steps += [
                qual_step,
                dict(name='qual_captures', materialize=True,
                     sql=f"SELECT {','.join(CAPTURE_COLUMNS)},url,media_type,new_line FROM capture_rows WHERE qual_row"),
                *(_qual_step(qual_model[name]) for name in ('url_state_qualified_urls', 'url_state_latest_qualification')),
            ]
            queries.append(dict(name='qual_states', sql=QUAL_STATES_SQL))
    return run_job(work / 'job', engine, inputs=inputs, steps=steps, outputs=[], queries=queries)


def _side_url_meetings(d, side):
    """`(url, event_id, meeting_date)` pairs for `moved_url_candidates` on `side` (`base` or `candidate`),
    mirroring `url_state_meeting_dates` (`archive_model.py`, `source-annotations-addresses.sql`)."""
    parts = [f"""SELECT u.url,m.event_id,m.meeting_date
        FROM moved_url_candidates u JOIN {side}_meetings m ON m.event_id=coalesce(
            try_cast(nullif(regexp_extract(u.url,'(?i)/committee-meeting/[0-9]+/[a-z]+/([0-9]+)',1),'') AS BIGINT),
            try_cast(nullif(regexp_extract(u.url,'(?i)[?&]eventid=([0-9]+)',1),'') AS BIGINT),
            try_cast(nullif(regexp_extract(u.url,'(?i)^https?://docs[.]house[.]gov/meetings/[^/]+/[^/]+/[0-9]{{8}}/(?:HHRG|HMKP|HMTG)?([0-9]+)(?:/|$)',1),'') AS BIGINT),
            try_cast(nullif(regexp_extract(u.url,'(?i)^https?://(?:www[.])?congress[.]gov/[0-9]+/meeting/(?:house|senate|joint)/([0-9]+)(?:/|$)',1),'') AS BIGINT))
        WHERE m.meeting_date IS NOT NULL"""]
    doc_refs = d.arrow_types(side, 'meetings').get('document_references')
    if doc_refs is not None and (pa.types.is_list(doc_refs) or pa.types.is_large_list(doc_refs)):
        url_expr = ('ref.url' if pa.types.is_struct(doc_refs.value_type) and doc_refs.value_type.get_field_index('url') >= 0
                    else 'ref')
        parts.append(f"""SELECT u.url,m.event_id,m.meeting_date FROM moved_url_candidates u
            JOIN (SELECT event_id,meeting_date,{url_expr} AS doc_url
                  FROM (SELECT event_id,meeting_date,unnest(document_references) AS ref FROM {side}_meetings
                        WHERE meeting_date IS NOT NULL AND document_references IS NOT NULL)) m
              ON u.url=m.doc_url""")
    if (d.has(side, 'sources') and d.has(side, 'list')
            and {'list_row', 'url'} <= set(d.columns(side, 'sources'))
            and 'meeting_keys' in d.columns(side, 'list')):
        parts.append(f"""SELECT u.url,m.event_id,m.meeting_date FROM moved_url_candidates u
            JOIN {side}_sources s ON u.url=s.url
            JOIN (SELECT file_row_number AS list_row,try_cast(unnest(meeting_keys) AS BIGINT) AS event_id
                  FROM {side}_list WHERE meeting_keys IS NOT NULL) l ON s.list_row=l.list_row
            JOIN {side}_meetings m ON m.event_id=l.event_id
            WHERE m.meeting_date IS NOT NULL""")
    return f"SELECT DISTINCT url,event_id,meeting_date FROM ({' UNION ALL '.join(parts)})"


def _mark_moved_meeting_dates(d, updated_events):
    """Set `url_pairs.date_moved` where a Congress.gov meeting update moved the effective
    `recheck_meeting_date` from `b.recheck_meeting_date` to `c.recheck_meeting_date` (ct-rhqw).
    Returns the `url` set of `date_moved` rows so `capture_job` can verify live bands."""
    if not updated_events or not (d.has('base', 'meetings') and d.has('candidate', 'meetings')):
        return set()
    if not {'event_id', 'meeting_date'} <= set(d.columns('base', 'meetings')) & set(d.columns('candidate', 'meetings')):
        return set()
    d.table('moved_url_candidates',
            'SELECT url FROM url_pairs WHERE b.attempts>0 AND b.recheck_meeting_date IS DISTINCT FROM c.recheck_meeting_date')
    if not d.one('SELECT count(*) FROM moved_url_candidates'):
        return set()
    d.table('base_url_meetings', _side_url_meetings(d, 'base'))
    d.table('cand_url_meetings', _side_url_meetings(d, 'candidate'))
    ev_list = ','.join(str(int(e)) for e in updated_events)
    fallback = "try_strptime(nullif(regexp_extract(u.url,'(?i)^https?://docs[.]house[.]gov/meetings/[^/]+/[^/]+/([0-9]{8})/',1),''),'%Y%m%d')::DATE"
    d.table('moved_url_verified', f"""WITH delta AS (
          SELECT * FROM base_url_meetings EXCEPT SELECT * FROM cand_url_meetings
          UNION ALL
          SELECT * FROM cand_url_meetings EXCEPT SELECT * FROM base_url_meetings),
        eff AS (
          SELECT u.url,
            coalesce((SELECT min(meeting_date) FROM base_url_meetings b WHERE b.url=u.url),{fallback}) AS old_eff,
            coalesce((SELECT min(meeting_date) FROM cand_url_meetings c WHERE c.url=u.url),{fallback}) AS new_eff
          FROM moved_url_candidates u)
        SELECT p.url FROM url_pairs p JOIN eff e ON e.url=p.url
        WHERE p.b.attempts>0
          AND EXISTS (SELECT 1 FROM delta d WHERE d.url=p.url)
          AND NOT EXISTS (SELECT 1 FROM delta d WHERE d.url=p.url AND d.event_id NOT IN ({ev_list}))
          AND e.old_eff IS DISTINCT FROM e.new_eff
          AND p.b.recheck_meeting_date IS NOT DISTINCT FROM e.old_eff
          AND p.c.recheck_meeting_date IS NOT DISTINCT FROM e.new_eff""")
    verified = {u for (u,) in d.rows('SELECT url FROM moved_url_verified')}
    if verified:
        d.con.execute("""CREATE OR REPLACE TEMP TABLE url_pairs AS
            SELECT u.* REPLACE ((u.url IN (SELECT url FROM moved_url_verified)) AS date_moved) FROM url_pairs u""")
    return verified


def url_state_proof(d, candidate_dir, *, engine, captures, new_receipts, work, keys=(), held_receipts=(),
                    updated_events=(), qualification_files=()):
    """Check a capture night's url_state rows against the receipts new to the release (ct-9j3z).

    Returns (reasons, summary, page_keys, lines, trace). reasons is empty when every changed or
    added row is exactly what the new lines imply. page_keys (hex) are the pages behind newly
    queued links and lines the new (receipt_key, receipt_line, requested_url) lines; the caller
    traces both to raw. trace holds the receipt lines of `keys` (the new documents' bodies) and of
    those pages, from the same job; None when the proof stops before the job. summary counts each url_state group's rows and how many are
    implied.

    New lines: the model's own url_state_lines, run by the engine over `captures` restricted to
    `new_receipts` (the candidate's receipts absent from the live set). The model's own latest and
    band steps (archive_url_state) then give each address's newest new line and its interval, fed
    the candidate's published recheck_meeting_date. So the gate keeps no second copy of the fold or
    of the band rule; what makes this a check is its inputs: lines, times, statuses and families
    come from the candidate build's pinned capture table (written by ingest rather than the archive
    model), every line is confirmed in raw by the caller, and a meeting date the live release
    published must be kept unless a Congress.gov meeting update in `updated_events` moved that
    meeting's date (`_mark_moved_meeting_dates`),
    in which case `capture_job` also verifies the recomputed band against `held_receipts` (ct-rhqw).
    Per address (`_url_state_rules`):
      fetched, before or now: at least one new line (unless its meeting date moved under `updated_events`);
        attempts = live + new lines; when the newest new line is later than the live last_attempt
        (a tie refuses) it sets last_attempt, last_status and last_outcome, and next_attempt_at =
        last_attempt + its band; otherwise last_attempt, last_status and last_outcome do not move
        (and next_attempt_at moves only to last_attempt + its band under the updated meeting date);
        last_good_at is the later of the live value and the newest new line the
        model's own good-fetch steps (good-fetches.sql, url_state_good_lines) call good;
        recheck_meeting_date equals the live value when the live release had scheduled the address
        (or the updated meeting date when a Congress.gov update moved it);
        linked_from is empty; every other column is unchanged.
      added with attempts: the same with no live values, so its meeting date is taken as published;
        at most AUTOMATIC_FIRST_SCHEDULE_CAP such first schedules carrying a date in one night.
      queued (added, or queued in both): no new line, no schedule, at least one linking page, every
        live page kept; each page the live row did not list must come from new receipts only.
      Every address with a new line must have a changed or added row. A removed address, or a
      change to any other column, is its own comparison group, refused before this proof runs.
    Cannot see: a wrong meeting association on a first schedule (no live value to keep; like any
    value of an added row it is taken as published); whether a page really links its queued
    address (the reading is the model's); a change to the fold or band code that touches only new
    lines (the gate runs the same code). Taken from the capture table, not raw: a line's time,
    status and outcome (raw is read for the request URL and bodies only; review W7). Unchecked on
    an added row: its other columns, such as capture_disposition (W8). A new receipt that replays
    an older line under a new key counts as one more attempt; only a replay of the newest line is
    caught, by the tie rule (W6).
    Cost: the two url_state files are joined once here (O(rows), about 1.2M), keeping only the
    changed and added rows, each side as a struct; then `capture_job`, one scan of the capture
    input. The comparison joins the same two files once more on its own connection.
    """
    columns = {side: set(d.columns(side, 'url_state')) if d.has(side, 'url_state') else set() for side in ('base', 'candidate')}
    # Both releases must publish both facts: the rules read the live and the candidate values. The first
    # candidate with the columns meets a live release without them, once; it refuses here, plainly.
    missing = [f'automatic causes: url_state cannot be traced: {name} publishes no {", ".join(absent)}'
               for side, name in (('base', 'the live release'), ('candidate', 'the candidate'))
               if (absent := [f for f in ('recheck_meeting_date', 'linked_from') if f not in columns[side]])]
    if missing:
        return missing, {}, set(), [], None
    common = sorted(columns['base'] & columns['candidate'] - {'requested_url'})
    # The one join of the two files: changed and added rows, the live row `b` and the candidate's `c`.
    d.table('url_pairs', f"""SELECT c.requested_url AS url,b,c,false AS date_moved FROM candidate_url_state c
        LEFT JOIN base_url_state b ON b.requested_url=c.requested_url
        WHERE b.requested_url IS NULL OR {' OR '.join(f'b.{column} IS DISTINCT FROM c.{column}' for column in common)}""")
    recheck_urls = _mark_moved_meeting_dates(d, updated_events)
    has_capture_reason = 'capture_reason' in common and 'capture_disposition' in common
    qual_urls = ({u for (u,) in d.rows(
        "SELECT url FROM url_pairs WHERE (b.requested_url IS NOT NULL AND b.capture_reason IS DISTINCT FROM c.capture_reason) "
        "OR (b.requested_url IS NULL AND c.attempts>0)")}
        if has_capture_reason else set())
    pages = {key.hex() for (key,) in d.rows("""SELECT DISTINCT k FROM (SELECT url,unnest(c.linked_from) AS k FROM url_pairs WHERE c.attempts=0)
        ANTI JOIN (SELECT url,unnest(b.linked_from) AS k FROM url_pairs WHERE b.requested_url IS NOT NULL) USING(url,k)""")}
    dated = d.one('SELECT count(*) FROM url_pairs WHERE c.attempts>0 AND coalesce(b.attempts,0)=0 AND c.recheck_meeting_date IS NOT NULL')
    result = capture_job(work, engine, captures, keys=set(keys) | pages, new_receipts=new_receipts,
                         held_receipts=held_receipts, recheck_urls=recheck_urls,
                         qual_urls=qual_urls, qualification_files=qualification_files,
                         candidate_state=Path(candidate_dir) / 'url_state.parquet')
    d.con.register('url_new_lines', pa.Table.from_pylist(result['lines'], schema=pa.schema([
        ('receipt_key', pa.string()), ('receipt_line', pa.int32()), ('requested_url', pa.string()), ('t', pa.int64()), ('good', pa.bool_())])))
    d.con.register('url_newest', pa.Table.from_pylist(result['newest'], schema=pa.schema([
        ('requested_url', pa.string()), ('t', pa.int64()), ('s', pa.int32()), ('o', pa.string()), ('interval_seconds', pa.int64())])))
    d.con.register('url_rechecked', pa.Table.from_pylist(result.get('rechecked', []), schema=pa.schema([
        ('requested_url', pa.string()), ('t', pa.int64()), ('interval_seconds', pa.int64())])))
    d.con.register('url_qual_states', pa.Table.from_pylist(result.get('qual_states', []), schema=pa.schema([
        ('requested_url', pa.string()), ('url_qualified', pa.bool_()), ('new_body_qualified', pa.bool_())])))
    d.table('url_rows', f"""WITH p AS (SELECT requested_url,count(*) AS n,
          max(t) FILTER (WHERE good) AS good FROM url_new_lines GROUP BY 1)
        SELECT u.url,b.requested_url IS NOT NULL AS live,c.attempts>0 AS attempted,
          {''.join(f'b.{column} IS DISTINCT FROM c.{column} AS "moved {column}",' for column in common if column in URL_STATE_COLUMNS)}
          {_url_state_rules(has_capture_reason=has_capture_reason, has_qual_proof=bool(qualification_files))} AS reason
        FROM url_pairs u LEFT JOIN p ON p.requested_url=u.url
        LEFT JOIN url_newest x ON x.requested_url=u.url
        LEFT JOIN url_rechecked r ON r.requested_url=u.url
        LEFT JOIN url_qual_states q ON q.requested_url=u.url""")
    reasons = [f'automatic causes: url_state: {count} rows: {reason} (first {urls})' for reason, count, urls in d.rows(
        'SELECT reason,count(*),list(url ORDER BY url)[1:3] FROM url_rows WHERE reason IS NOT NULL GROUP BY 1 ORDER BY 1')]
    reasons += over_cap(dated, 'first schedules with a meeting date', AUTOMATIC_FIRST_SCHEDULE_CAP)
    unaccounted = d.one('SELECT count(*) FROM (SELECT DISTINCT requested_url FROM url_new_lines) ANTI JOIN url_rows ON url=requested_url')
    if unaccounted:
        reasons.append(f'automatic causes: url_state: {unaccounted} addresses with new lines have no changed or added row in the candidate')
    counts = 'SELECT count(*),count(*) FILTER (WHERE reason IS NULL) FROM url_rows WHERE '
    summary = {f'changed {column}': list(d.rows(f'{counts}live AND "moved {column}"')[0])
               for column in URL_STATE_COLUMNS if column in common}
    summary[f'added URLs: {ATTEMPTED_URLS}'] = list(d.rows(f'{counts}NOT live AND attempted')[0])
    summary[f'added URLs: {QUEUED_URLS}'] = list(d.rows(f'{counts}NOT live AND NOT attempted')[0])
    summary['first schedules with a meeting date'] = [dated, AUTOMATIC_FIRST_SCHEDULE_CAP]
    lines = [(r['receipt_key'], r['receipt_line'], r['requested_url']) for r in result['lines']]
    return reasons, summary, pages, lines, result['trace']


MEETING_UPDATES = 'meeting-updates'  # the morning report's file stem, beside the gate report (ct-rhqw)
# Meeting columns every read moves; the report names them only in its count of meetings.
QUIET = ('congress_gov_detail_observation', 'congress_gov_updated', 'publisher_status_observations', 'unlisted_subjects')
SHOWN = ('event_id', 'title', 'meeting_date', 'publisher_status', 'document_references', 'videos', 'sittings')


def _sitting(value):
    """One sitting as the report shows it: its start and the room or place."""
    if not isinstance(value, dict):
        return str(value)
    start = value.get('start')
    if hasattr(start, 'astimezone') and getattr(start, 'tzinfo', None) is not None:
        start = start.astimezone(timezone.utc)
    when = '' if start is None else start.strftime('%Y-%m-%d %H:%MZ') if hasattr(start, 'strftime') else str(start)
    where = str(value['place']) if value.get('place') else ' '.join(
        str(value[k]) for k in ('room', 'building', 'address') if value.get(k))
    return f'{when} {where}'.strip() or '(unnamed)'


def _link(value):
    """A document or video link as the report shows it: its name, or its address."""
    if isinstance(value, dict):
        return value.get('name') or value.get('description') or value.get('url') or '(unnamed)'
    return str(value)


def _multiset_moved(before, after):
    """The items of `before` not matched one for one in `after` (whole records, so a renamed link or a
    repeated entry shows)."""
    rest, out = [json.dumps(a, sort_keys=True, default=str) for a in after], []
    for item in before:
        key = json.dumps(item, sort_keys=True, default=str)
        if key in rest:
            rest.remove(key)
        else:
            out.append(item)
    return out


def meeting_updates(report, base_dir, candidate_dir):
    """The morning report's entries (ct-rhqw): for each Congress.gov meeting the comparison set apart as
    updated (`release_comparison.updated_meetings`), what changed between the live release and the
    candidate: title, date and status as they were and are; Congress.gov witnesses added and removed
    (by name and organization) and the live witness keys the candidate map does not resolve to one
    witness; document links, videos and sittings added and removed, compared as whole records; and
    any other column that moved. Reads the two releases' meetings, witnesses and map for those
    meetings only."""
    import duckdb
    ids = report['files'].get('meetings.parquet', {}).get('congress_gov_updates') or []
    if not ids:
        return []
    con = duckdb.connect()
    con.execute('SET threads=1')
    events, occasions = ','.join(str(int(i)) for i in ids), ','.join(f"'meeting:{int(i)}'" for i in ids)
    rows = lambda path, where: con.execute(f"SELECT * FROM read_parquet('{path}') WHERE {where}").to_arrow_table().to_pylist()
    def side(directory):
        directory = Path(directory)
        meetings = {r['event_id']: r for r in rows(directory / 'meetings.parquet', f'event_id IN ({events})')}
        people, all_keys = {}, {}
        if (directory / 'witnesses.parquet').exists():
            for w in rows(directory / 'witnesses.parquet', f"source='congress_gov' AND occasion IN ({occasions})"):
                ev = int(w['occasion'].split(':')[1])
                name = (w.get('name') or '(unnamed)') + (f" ({w['organization']})" if w.get('organization') else '')
                all_keys.setdefault(ev, []).append((w['witness_key'], name))
                if w.get('listing_status', 'listed') != 'no_longer_listed':
                    people.setdefault(ev, []).append((w.get('display_order') or 0, w['witness_key'], name))
        return meetings, {event: sorted(found) for event, found in people.items()}, all_keys
    (old, old_people, old_all), (new, new_people, new_all) = side(base_dir), side(candidate_dir)
    base_dir, candidate_dir = Path(base_dir), Path(candidate_dir)
    quote = lambda keys: ','.join("'" + str(k).replace("'", "''") + "'" for k in keys)
    lost = {}
    old_keys = {key: (event, name) for event, found in old_all.items() for key, name in found}
    hist_keys = {}
    if (base_dir / 'witness_key_map.parquet').exists():
        map_cols = set(pq.read_schema(base_dir / 'witness_key_map.parquet').names)
        if {'old_key', 'status', 'occasion', 'source'} <= map_cols:
            for r in rows(base_dir / 'witness_key_map.parquet', f"source='congress_gov' AND occasion IN ({occasions})"):
                if r['old_key'] not in old_keys:
                    hist_keys[r['old_key']] = (int(r['occasion'].split(':')[1]), 'historical', r['status'] == 'unambiguous')
    tracked = [(k, ev, name, True) for k, (ev, name) in old_keys.items()] + [
        (k, ev, label, ok) for k, (ev, label, ok) in hist_keys.items()]
    if tracked:
        current_by_event = {event: {key for key, _ in found} for event, found in new_all.items()}
        cand_map = ({r['old_key']: r for r in rows(candidate_dir / 'witness_key_map.parquet', f"old_key IN ({quote([k for k, *_ in tracked])})")}
                    if (candidate_dir / 'witness_key_map.parquet').exists() else {})
        targets = {m['witness_key'] for m in cand_map.values() if m.get('witness_key')} | {k for k, *_ in tracked}
        published = ({r['witness_key'] for r in rows(candidate_dir / 'witnesses.parquet', f'witness_key IN ({quote(targets)})')}
                     if targets and (candidate_dir / 'witnesses.parquet').exists() else set())
        collisions = set()
        check_targets = ({m['witness_key'] for m in cand_map.values() if m.get('status') == 'unambiguous' and m.get('witness_key') in published}
                         | {k for keys in current_by_event.values() for k in keys})
        if check_targets and (candidate_dir / 'witness_key_map.parquet').exists() and (candidate_dir / 'witnesses.parquet').exists():
            from viewer_publication.release_comparison import witness_collision_sql
            con.execute(f"""CREATE TEMP VIEW rc_targets AS SELECT m.old_key,m.witness_key
              FROM read_parquet('{candidate_dir / 'witness_key_map.parquet'}') m
              JOIN read_parquet('{candidate_dir / 'witnesses.parquet'}') w USING(witness_key)
              WHERE m.status='unambiguous' AND m.witness_key IN ({quote(check_targets)})""")
            bw_rel = f"read_parquet('{base_dir / 'witnesses.parquet'}')" if (base_dir / 'witnesses.parquet').exists() else None
            bm_path = base_dir / 'witness_key_map.parquet'
            bm_ok = bm_path.exists() and {'old_key', 'witness_key', 'status'} <= set(pq.read_schema(bm_path).names)
            bm_rel = f"read_parquet('{bm_path}')" if bm_ok else None
            collisions = {r[0] for r in con.execute(witness_collision_sql(
                rc_rel='rc_targets', base_witnesses_rel=bw_rel, base_map_rel=bm_rel, has_base_map_cols=bm_ok)).fetchall()}
        for key, event, label, was_unambiguous in tracked:
            on_event = current_by_event.get(event, set())
            if key in on_event:
                if key in collisions:
                    lost.setdefault(event, []).append(f'{key} ({label}): collides on {key}')
                continue
            if not was_unambiguous:
                if key not in cand_map and key not in published:
                    lost.setdefault(event, []).append(f'{key} ({label}): no map row')
                continue
            m = cand_map.get(key)
            if m is None:
                reason = f'not on meeting:{event}' if key in published else 'no map row'
                lost.setdefault(event, []).append(f'{key} ({label}): {reason}')
            elif m['status'] != 'unambiguous':
                lost.setdefault(event, []).append(f"{key} ({label}): {m['status']}")
            else:
                wk = m.get('witness_key')
                if not wk or wk not in published:
                    lost.setdefault(event, []).append(f'{key} ({label}): successor {wk} not published')
                elif wk not in on_event or (m.get('occasion') is not None and m.get('occasion') != f'meeting:{event}') or (
                        m.get('source') is not None and m.get('source') != 'congress_gov'):
                    lost.setdefault(event, []).append(f'{key} ({label}): successor {wk} not on meeting:{event}')
                elif wk in collisions:
                    lost.setdefault(event, []).append(f'{key} ({label}): collides on {wk}')
    result = []
    for event in ids:
        now, was = new[event], old.get(event)
        entry = dict(event_id=event, title=now.get('title'), meeting_date=str(now['meeting_date']) if now.get('meeting_date') else None,
                     first_stated=was is None)
        for key in ('title', 'meeting_date', 'publisher_status'):
            if was is not None and was.get(key) != now.get(key):
                entry[key + '_was'] = None if was.get(key) is None else str(was.get(key))
                entry[key + '_now'] = None if now.get(key) is None else str(now.get(key))
        for key, label, show in (('document_references', 'documents', _link), ('videos', 'videos', _link), ('sittings', 'sittings', _sitting)):
            before, after = (was or {}).get(key) or [], now.get(key) or []
            if key == 'document_references':
                strip = lambda items: [{k: v for k, v in r.items() if k not in ('listing_status', 'last_listed_on', 'unlisted_since', 'unlisted_by_record_sha')}
                                       if isinstance(r, dict) else r
                                       for r in items if not isinstance(r, dict) or r.get('listing_status', 'listed') != 'no_longer_listed']
                before, after = strip(before), strip(after)
            entry[label + '_added'] = [show(v) for v in _multiset_moved(after, before)]
            entry[label + '_removed'] = [show(v) for v in _multiset_moved(before, after)]
        people_before = [name for _, _, name in old_people.get(event, [])]
        people_after = [name for _, _, name in new_people.get(event, [])]
        entry['witnesses_added'] = _multiset_moved(people_after, people_before)
        entry['witnesses_removed'] = _multiset_moved(people_before, people_after)
        entry['keys_lost'] = sorted(lost.get(event, []))
        entry['also_changed'] = sorted(k for k in now if k not in (*SHOWN, *QUIET) and was is not None and was.get(k) != now.get(k))
        result.append(entry)
    return result


def _plural(n, word):
    return f'{n} {word}' + ('' if n == 1 else 'es' if word.endswith('s') else 's')


def write_meeting_updates(report, base_dir, candidate_dir, folder, refused=()):
    """Write the morning report as `meeting-updates.txt` (plain, one block per meeting) and
    `meeting-updates.json` (the entries, whether the release check cleared, and one summary `line` for
    the nightly summary) into `folder`, when the comparison names any Congress.gov meeting update. A
    night the gates `refused` says so first, with its reasons: its updates waited, none published.
    Later publication steps can still stop a cleared night; the nightly summary's status says so.
    Returns the line, or None."""
    entries = meeting_updates(report, base_dir, candidate_dir)
    if not entries:
        return None
    count = _plural(len(entries), 'Congress.gov meeting update')
    pair = f"{report['base_release'][:12]} to {report['candidate_release'][:12]}"
    if refused:
        text = [f'STOPPED at the release check, nothing published ({pair}): {count} waited, for these reasons (ct-rhqw):',
                *(f'  {reason}' for reason in list(refused)[:10]), *([f'  and {len(refused) - 10} more'] if len(refused) > 10 else []), '']
    else:
        text = [f'Cleared the release check: {count} ({pair}, ct-rhqw).', '']
    parts = []
    for e in entries:
        head = f"{e['event_id']} {e['title'] or '(no title)'} ({e['meeting_date'] or 'no date'})"
        text.append(head + (' - first stated' if e['first_stated'] else ''))
        changed = ['new'] if e['first_stated'] else []
        for key, label in (('title', 'title'), ('meeting_date', 'date'), ('publisher_status', 'status')):
            if key + '_was' in e:
                text.append(f"  {label}: {e[key + '_was']} -> {e[key + '_now']}")
                changed.append(label)
        for key, noun in (('witnesses', 'witness'), ('documents', 'document'), ('videos', 'video'), ('sittings', 'sitting')):
            for direction, sign in (('added', '+'), ('removed', '-')):
                found = e[f'{key}_{direction}']
                if found:
                    text.append(f'  {key} {direction}: ' + '; '.join(found))
                    changed.append(sign + _plural(len(found), noun))
        if e['keys_lost']:
            text.append('  witness keys lost (no single successor): ' + '; '.join(e['keys_lost']))
            changed.append(_plural(len(e['keys_lost']), 'lost key'))
        if e['also_changed']:
            text.append('  also changed: ' + ', '.join(e['also_changed']))
            changed += e['also_changed']
        if text[-1] == head and not e['first_stated']:
            text.append('  read again with new bytes; no title, date, status, witness, document, video or sitting change')
        parts.append(f"{e['event_id']} ({', '.join(changed) or 'read again'})")
        text.append('')
    shown = parts[:12] + ([f'and {len(parts) - 12} more'] if len(parts) > 12 else [])
    line = (f"STOPPED at the release check, nothing published; {count} waited: " if refused
            else f"Cleared the release check with {count}: ") + '; '.join(shown)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{MEETING_UPDATES}.txt').write_text('\n'.join(text))
    (folder / f'{MEETING_UPDATES}.json').write_text(json.dumps(dict(line=line, cleared=not refused, reasons=list(refused),
                                                                   meetings=entries), indent=1, default=str) + '\n')
    return line


def untraceable_groups(report):
    """The differences the traced addition proof cannot decide: it stops on them before any check.

    Everything but an addition it knows how to trace: a changed value, a removal, a group outside
    its lists. Re-fetch groups change no content and have their own check, so they are not here.
    `data_only_night` decides a night only when this is non-empty, so it never stands in for a
    proof that ran and refused.
    """
    known = lambda g: (
        (g['file'] == 'url_state.parquet' and (g['group'], g['cause']) in URL_STATE_GROUPS)
        or (g['file'], g['group'], g['cause']) in RECORDING_ADD_GROUPS | VERSION_KEY_ADD_GROUPS | SHARED_ADDRESS_ADD_GROUPS)
    return [g for g in (dict(group, file=name) for name, facts in report['files'].items() for group in facts['groups'])
            if not g.get('refetch_only') and not known(g) and (
                g.get('value') or g['count'] <= 0 or (g['file'], g['group']) not in AUTOMATIC_GROUPS)]


def automatic_causes(report, base_dir, candidate_dir, *, engine, captures, live_receipt_keys, read_receipt, work,
                     candidate_receipt_keys=None, recording_export=None, read_object=None, qualification_files=(),
                     diff=None):
    """Cause entries for a difference whose every row comes from receipts new to the release.

    Returns (entries, reasons); entries is empty unless every check passes: the proof is all or
    nothing, because a change no receipt explains is a sign that something else moved (a code or
    policy change), and while one stands no addition is attributed to receipts without a person.
    A new document is a candidate row none of whose link keys an earlier release published. Its
    body keys are joined to `captures` (the capture mapping, not the archive model) to find the
    receipt lines holding those bodies. A key the live release retired is absent from its links
    too, but a document that comes back is not new: published again, its key leaves the ledger,
    and that `retired_links` group is not an addition, so the proof stops above. Each line is then
    read from raw: its key must be outside the live release's receipt set, and the line itself must
    name the body's SHA-256. The set is the live release's own input record (every key its
    captures were read from), so "new" is by key, whatever the key's date: a backlog read oldest
    first is new without being recent (ct-gc99). Every capture line of a new document must
    qualify, so a body the live release also read is not new. Link, source and lookup additions
    must sit on new documents only. At most AUTOMATIC_ADDITION_CAP documents may be added this way
    in one night.
    url_state (ct-9j3z): every changed, added or removed row must be exactly what the lines of the
    candidate's receipts outside the live set imply (`url_state_proof`); each such line must be in
    raw with its own requested_url equal to the address, and each page behind a newly queued link is traced like a new
    document's body. This replaces ct-ud0b's rule that an added attempted address must have
    supplied a new document: a failed or repeated fetch is still a fetch.
    Cannot see: a bug that adds only wrong rows (wrong values on genuinely new receipts), or a
    new row whose receipts are new while the code that made it changed; the other gates still run.
    """
    from viewer_publication.release_comparison import Diff, documents
    reasons = []
    groups = report['failing']
    if not report['link_rule']['ok']:
        return [], ['automatic causes: the link rule failed']
    # Include already verified differences when deciding whether this is addition-only. The
    # re-fetch groups (ct-syp1 cache files, ct-uywf witness re-keys and meeting reads) change no
    # content, so they do not stop this proof; they get their own check below, against the capture
    # table. Any other verified group still stops it.
    every = [dict(group, file=name) for name, facts in report['files'].items() for group in facts['groups']]
    differences = [g for g in every if not g.get('refetch_only')]
    url_state = [g for g in differences if g['file'] == 'url_state.parquet' and (g['group'], g['cause']) in URL_STATE_GROUPS]
    recording_adds = [g for g in differences if (g['file'], g['group']) == ('recordings.parquet', 'added keys')]
    version_key_adds = [g for g in differences if (g['file'], g['group'], g['cause']) in VERSION_KEY_ADD_GROUPS]
    shared_addr_adds = [g for g in differences if (g['file'], g['group'], g['cause']) in SHARED_ADDRESS_ADD_GROUPS]
    other = untraceable_groups(report)
    if other:
        return [], [f'automatic causes: {group_id(g)} ({g["count"]}) is not an addition that can be traced' for g in other]
    if len(every) == 0:
        return [], []
    held = set(live_receipt_keys)
    if not held:
        # With nothing to be absent from, every receipt would count as new.
        return [], ['automatic causes: the live release has no receipt set to compare with']
    updated_events = report['files'].get('meetings.parquet', {}).get('congress_gov_updates') or []
    if len(every) > len(differences):
        publisher_adds = any(g.get('refetch_only') and g['group'] == 'added keys'
                             for g in report['files'].get('recordings.parquet', {}).get('groups', ()))
        reasons = cited_files_are_new(base_dir, candidate_dir, engine=engine, captures=captures, held=held,
                                      work=Path(work) / 'cited', updated_events=updated_events,
                                      candidate_receipt_keys=candidate_receipt_keys,
                                      check_added_recordings=publisher_adds, read_object=read_object)
        if reasons or not differences:
            return [], reasons
    owns_diff = diff is None
    if diff is None:
        d = Diff(Path(base_dir), Path(candidate_dir))
        d.documents = documents(d)
    else:
        d = diff
        if not hasattr(d, 'documents'):
            d.documents = documents(d)
    try:
        return _automatic_causes_with_diff(
            d, report, base_dir, candidate_dir, engine=engine, captures=captures, held=held,
            read_receipt=read_receipt, work=work, candidate_receipt_keys=candidate_receipt_keys,
            recording_export=recording_export, read_object=read_object,
            qualification_files=qualification_files, groups=groups, differences=differences,
            url_state=url_state, recording_adds=recording_adds, version_key_adds=version_key_adds,
            shared_addr_adds=shared_addr_adds, updated_events=updated_events, reasons=reasons,
        )
    finally:
        if owns_diff:
            d.con.close()


def _automatic_causes_with_diff(d, report, base_dir, candidate_dir, *, engine, captures, held, read_receipt, work,
                                candidate_receipt_keys, recording_export, read_object, qualification_files,
                                groups, differences, url_state, recording_adds, version_key_adds,
                                shared_addr_adds, updated_events, reasons):
    d.con.execute('DROP TABLE IF EXISTS added_documents')
    d.table('added_documents', 'SELECT file_row_number::INT r FROM candidate_list ANTI JOIN pairs ON file_row_number=lr')
    added = d.one('SELECT count(*) FROM added_documents')
    reasons += over_cap(added, 'added documents', AUTOMATIC_ADDITION_CAP)
    for table, fields in (('sources', 'url,member_path'), ('urls', 'lookup_key')):
        if d.has('candidate', table) and d.has('base', table):
            stray = d.one(f"""SELECT count(*) FROM (SELECT list_row,{fields} FROM candidate_{table}
                WHERE list_row NOT IN (SELECT r FROM added_documents)
                EXCEPT SELECT x.lr,{','.join('p.' + f for f in fields.split(','))} FROM base_{table} p JOIN pairs x ON p.list_row=x.pr)""")
            if stray:
                reasons.append(f'automatic causes: {stray} {table} rows were added to existing documents')
    keys = [r[0] for r in d.rows("SELECT DISTINCT lower(hex(link_key)) FROM candidate_links WHERE list_row IN (SELECT r FROM added_documents) ORDER BY 1")]
    if added:
        max_links = d.one("""SELECT coalesce(max(n),0) FROM (
            SELECT count(DISTINCT link_key) n FROM candidate_links WHERE list_row IN (SELECT r FROM added_documents) GROUP BY list_row)""")
        reasons += over_cap(max_links, 'link keys on one added document', AUTOMATIC_LINK_KEYS_PER_DOCUMENT_CAP,
                            'one added document may carry')
        reasons += over_cap(len(keys), 'added link keys', AUTOMATIC_ADDED_LINK_KEYS_CAP)
        for table, noun in (('sources', 'source rows'), ('urls', 'lookup rows')):
            if d.has('candidate', table):
                total_rows, max_rows = d.rows(f"""SELECT coalesce(sum(n),0), coalesce(max(n),0) FROM (
                    SELECT count(*) n FROM candidate_{table} WHERE list_row IN (SELECT r FROM added_documents) GROUP BY list_row)""")[0]
                reasons += over_cap(max_rows, f'{noun} on one added document', AUTOMATIC_ADDRESSES_PER_DOCUMENT_CAP,
                                    'one added document may carry')
                reasons += over_cap(total_rows, f'added {noun}', AUTOMATIC_ADDED_ADDRESSES_CAP)
    # A new document has no link key in the base. Its keys must account for
    # every added link key already counted by the comparison.
    added_links = sum(g['count'] for g in differences if (g['file'], g['group']) == ('links.parquet', 'added keys'))
    if len(keys) != added_links:
        reasons.append(f'automatic causes: {added_links} added link keys, {len(keys)} attached to new documents')
    if version_key_adds:
        empty_vk = 'CAST([] AS VARCHAR[])'
        for table in sorted({g['file'].removesuffix('.parquet') for g in version_key_adds}):
            if d.has('base', table) and d.has('candidate', table):
                bad_vk = d.one(f"""WITH chg AS (
                      SELECT o.pr,coalesce(p.version_keys,{empty_vk}) AS pk,coalesce(l.version_keys,{empty_vk}) AS lk
                      FROM one_to_one o
                      JOIN base_{table} p ON p.file_row_number=o.pr
                      JOIN candidate_{table} l ON l.file_row_number=o.lr
                      WHERE p.version_keys IS DISTINCT FROM l.version_keys),
                    added_vk AS (
                      SELECT DISTINCT unnest(coalesce(a.version_keys,{empty_vk})) AS vk
                      FROM added_documents ad JOIN candidate_{table} a ON a.file_row_number=ad.r),
                    lost AS (
                      SELECT DISTINCT pr FROM chg, unnest(pk) AS t(k) WHERE NOT list_contains(lk, k)),
                    unshared AS (
                      SELECT DISTINCT pr FROM chg, unnest(lk) AS t(k)
                      WHERE NOT list_contains(pk, k) AND k NOT IN (SELECT vk FROM added_vk))
                  SELECT count(*) FROM (SELECT pr FROM lost UNION SELECT pr FROM unshared)""")
                if bad_vk:
                    reasons.append(f'automatic causes: {bad_vk} {table} rows changed version_keys outside added documents')
    if shared_addr_adds:
        addr_fields = {'sources': 'url,member_path', 'urls': 'lookup_key'}
        for table in sorted({g['file'].removesuffix('.parquet') for g in shared_addr_adds}):
            fields = addr_fields[table]
            if d.has('base', table) and d.has('candidate', table):
                lost_addr = d.one(f"""SELECT count(*) FROM (
                    SELECT DISTINCT {','.join('p.' + f for f in fields.split(','))},x.lr AS r
                    FROM base_{table} p JOIN pairs x ON p.list_row=x.pr
                    EXCEPT SELECT DISTINCT {fields},list_row AS r FROM candidate_{table})""")
                if lost_addr:
                    reasons.append(f'automatic causes: {lost_addr} {table} rows were removed from existing documents')
    added_videos, recording_links, recording_pages = {}, {}, {}
    if recording_adds:
        added_videos = {vk: set() for vk, in d.rows("""SELECT video_key FROM candidate_recordings
            ANTI JOIN base_recordings USING(video_key) WHERE coalesce(len(event_ids),0)=0""")}
        reasons += over_cap(len(added_videos), 'added recordings', AUTOMATIC_ADDITION_CAP)
        if len(added_videos) != sum(g['count'] for g in recording_adds):
            reasons.append('automatic causes: added recording keys differ from the comparison')
        if not reasons and recording_export is not None and read_object is not None:
            recording_links = _recording_page_bodies(added_videos, recording_export)
    if not keys and len(url_state) + len(recording_adds) < len(differences):
        reasons.append('automatic causes: no new document carries a key to trace')
    if reasons:
        return [], reasons
    # From here every check runs and every reason is kept, so a refused night names all it found.
    # One engine job for the trace and the url_state proof: one scan of the capture input.
    summary, pages, url_lines, lines = {}, set(), [], None
    trace_keys = set(keys) | {body[:16] for body in recording_links}
    work = Path(work)
    if url_state and candidate_receipt_keys is None:
        reasons.append("automatic causes: url_state needs the candidate's receipt set")
    elif url_state:
        reasons, summary, pages, url_lines, lines = url_state_proof(
            d, candidate_dir, engine=engine, captures=captures, new_receipts=set(candidate_receipt_keys) - held,
            held_receipts=held, updated_events=updated_events, work=work / 'url-state', keys=trace_keys,
            qualification_files=qualification_files)
    if lines is None:
        lines = capture_job(work / 'trace', engine, captures, keys=trace_keys)['trace'] if trace_keys else []
    if added_videos:
        from viewer_publication.data_only_night import added_recording_pages
        new = set(candidate_receipt_keys or ()) - held
        sources = _prove_recording_pages(added_videos, recording_links, lines, new, read_receipt, read_object)
        recording_pages, refused = added_recording_pages(added_videos, sources, new)
        reasons += refused
        # Recording pages can have alternate sources. The document and queued-page rule
        # below requires every capture of those specific keys to be new.
        required = set(keys) | pages
        lines = [r for r in lines if r['prefix'] in required]
    work.mkdir(parents=True, exist_ok=True)
    traced = {row['prefix'] for row in lines}
    for kind, missing in (('new document', [k for k in keys if k not in traced]),
                          ('queued link page', sorted(pages - traced))):
        if missing:
            reasons.append(f'automatic causes: {len(missing)} {kind} keys have no capture to trace (first {missing[:3]})')
    wanted_receipts = {}
    for row in lines:
        key = row['receipt_key']
        if key not in held:
            line_no = row['receipt_line']
            wanted_receipts.setdefault(key, set())
            if isinstance(line_no, int) and line_no >= 1:
                wanted_receipts[key].add(line_no)
    for key, line_no, _ in url_lines:
        wanted_receipts.setdefault(key, set())
        if isinstance(line_no, int) and line_no >= 1:
            wanted_receipts[key].add(line_no)
    fetched_lines = _fetch_receipt_lines(read_receipt, wanted_receipts)
    facts = {}

    def line_facts(key, line):
        """One raw receipt line's bodies and strings, each receipt read once."""
        if (key, line) not in facts:
            text = fetched_lines.get(key, {}).get(line) if isinstance(line, int) else None
            facts[key, line] = _raw_line_facts(text) if text is not None else (set(), None)
        return facts[key, line]
    for row in lines:
        key = row['receipt_key']
        if key in held:
            reasons.append(f'automatic causes: {key} is already in the live release')
        elif row['sha'] not in line_facts(key, row['receipt_line'])[0]:
            reasons.append(f'automatic causes: {key}:{row["receipt_line"]} does not name body {row["sha"][:12]} in raw')
    for key, line, url in url_lines:
        request = line_facts(key, line)[1]
        if request is None:
            reasons.append(f'automatic causes: {key}:{line} names no requested_url in raw, so it cannot be matched to {url}')
        elif request != url:
            reasons.append(f'automatic causes: {key}:{line} requests {request} in raw, not {url}')
    if reasons:
        return [], sorted(set(reasons))
    evidence = work / 'automatic-trace.json'
    supporting_receipts = wanted_receipts.keys() | {source['receipt_key'] for source in recording_pages.values()}
    evidence.write_text(json.dumps(dict(live_receipts=len(held), new_receipts=len(supporting_receipts), lines=lines,
                                        recording_pages=recording_pages,
                                        url_state=dict(groups=summary, lines=len(url_lines), queued_link_pages=sorted(pages))),
                                   indent=1, default=str) + '\n')
    pin = cause_evidence_pin(evidence)
    bookkeeping = {group_id(g) for g in url_state}
    recording_ids = {group_id(g) for g in recording_adds}
    edition_ids = {group_id(g) for g in [*version_key_adds, *shared_addr_adds]}
    return [dict(id=group_id(g), count=g['count'], disposition='explained', evidence=[pin], automatic=True,
                 **(dict(cause=URL_STATE_CAUSE, tickets=['ct-9j3z']) if group_id(g) in bookkeeping else
                    dict(cause=AUTOMATIC_CAUSE, tickets=['ct-zdj8']) if group_id(g) in recording_ids else
                    dict(cause=AUTOMATIC_CAUSE, tickets=['ct-jcnd']) if group_id(g) in edition_ids else
                    dict(cause=AUTOMATIC_CAUSE, tickets=['ct-ud0b']))) for g in groups], []


def group_id(group):
    return f'{group["file"]}|{group["group"]}|{group["cause"]}'


def named_corrections(rule, corrections):
    """Split the link rule's changed answers into those a correction names and the rest (ct-4nax).

    Owner decision 2026-11-10, "Accept named corrections": a live link key, lookup key or address
    that answers another file passes only where the reviewed record names it as a correction: same
    kind, same key, and bodies equal to the report's (for a lookup key or address, either the one
    file every candidate row shows or the exact sorted list of distinct files its candidate rows show).
    Returns ({kind: waived keys}, {kind: refusal
    reasons}, reasons for corrections that match nothing). A key with any unnamed answer is
    refused; so is every key beyond the report's sample, which no entry can be matched against;
    and an entry that waives nothing refuses the record, so a stale or padded list cannot pass.
    One dictionary of corrections, one pass over the answers: O(findings + corrections).
    The bodies compared are the gate's own comparison's, never the record's.
    Cannot see: whether the candidate file is the right document, or whether a change was meant
    at all. A list copied from the report passes; only the review stands between them. That is
    the reviewed record's claim; ct-faan is the form that proves it from the published rejection
    records.
    """
    named = {(c['kind'], c['key'], c['live_body']): _wanted_bodies(c) for c in corrections}
    proven_entries = rule.get('proven_corrections', [])
    proven_map = {(p['kind'], p['key'], p['live_body']): p['candidate_body'] for p in proven_entries}
    proven_keys_by_kind = {kind: sorted({p['key'] for p in proven_entries if p['kind'] == kind}) for kind in CORRECTED}
    used, waived, refused = set(), {}, {}
    for kind, (prefix, what) in CORRECTED.items():
        answers, unnamed = rule[f'{prefix}changed_answers'], set()
        proven_set = set(proven_keys_by_kind[kind])
        for answer in answers:
            name = (kind, answer['key'], answer['live_body'])
            shown = [answer['candidate_body']] if kind == 'link_key' else answer['candidate_bodies']
            in_named = name in named and shown == named[name]
            in_proven = name in proven_map and shown == [proven_map[name]]
            if in_named:
                used.add(name)
            if not (in_named or in_proven):
                unnamed.add(answer['key'])
        listed = sorted({answer['key'] for answer in answers})
        waived[kind] = [key for key in listed if key not in unnamed and key not in proven_set]
        beyond_proven = len(proven_set - set(listed))
        beyond = max(rule[f'{prefix}changed'] - len(listed) - beyond_proven, 0)
        refused[kind] = []
        if unnamed or beyond:
            # ct-4qld, ct-wscb: every key is named or proven, up to the report's sample; the report has its files.
            keys = f' ({", ".join(sorted(unnamed))})' if unnamed else ''
            refused[kind].append(f'link rule: {len(unnamed) + beyond} live {what} answer another file{keys}')
        if beyond:
            refused[kind].append(f'link rule: {beyond} live {what} that answer another file are beyond the '
                                 f"report's sample, so no correction can name them")
    # Whole bodies: a correction one character off must be told apart from the report's.
    stale = [f'cause record: correction {kind} {key} from {live} to {", ".join(b or "no usable primary" for b in named[kind, key, live])} matches no finding of the link rule'
             for kind, key, live in sorted(set(named) - used)]
    return waived, proven_keys_by_kind, refused, stale


def verdict(report, causes):
    """Every reason the gates refuse, each naming the rule it broke, plus the named-correction summary.

    Returns `(reasons, named_corrections)` without mutating `report`.
    A vanished key (missing), a successor that is not a published key (dangling), a key both
    published and retired (`published_and_retired`) and a check that could not run (unchecked)
    refuse whatever the record says: no record field touches them. A link key, lookup key or
    address that answers another file refuses unless proven by the candidate's published
    `corrections.parquet` (ct-faan) or named in the bound cause record (`named_corrections`, ct-4nax).
    """
    reasons = []
    rule = report['link_rule']
    bound = causes is not None and (causes['base_release_id'], causes['candidate_release_id']) == (
        report['base_release'], report['candidate_release'])
    waived, _proven, refused, stale = named_corrections(rule, causes.get('corrections', []) if bound else [])
    named_summary = {kind: dict(waived=len(keys), keys=keys) for kind, keys in waived.items()}
    if rule['missing']:
        reasons.append(f'link rule: {rule["missing"]} base link keys vanish (first {rule["missing_keys"][:5]})')
    if rule['dangling']:
        reasons.append(f'link rule: {rule["dangling"]} successors are not published keys (first {rule["dangling_keys"][:5]})')
    if rule.get('published_and_retired'):
        reasons.append(f'link rule: {rule["published_and_retired"]} candidate link keys are both published and retired '
                       f'(first {rule["published_and_retired_keys"][:5]})')
    reasons += refused['link_key']
    for missing_input in rule['unchecked']:
        reasons.append(f'link rule: not checked: {missing_input}')
    reasons += refused['lookup_key'] + refused['address']
    actual = {group_id(g): g['count'] for g in report['failing']}
    entries = {e['id']: e for e in (causes or {}).get('groups', [])}
    if causes is not None:
        for side, key in (('base', 'base_release'), ('candidate', 'candidate_release')):
            if causes[f'{side}_release_id'] != report[key]:
                reasons.append(f'cause record: bound to {side} {causes[f"{side}_release_id"][:12]}, actual {report[key][:12]}')
    reasons += stale
    for gid, count in sorted(actual.items()):
        if gid not in entries:
            reasons.append(f'comparison: no recorded cause for {gid} ({count})')
        elif entries[gid]['count'] != count:
            reasons.append(f'comparison: recorded count {entries[gid]["count"]} differs from {count} for {gid}')
    for gid in sorted(set(entries) - set(actual)):
        reasons.append(f'cause record: stale entry with no actual group: {gid}')
    return reasons, named_summary


def _is_declared_overrideable_auto_reason(reason, declared_gids, declared_files):
    """True only for data-only/unattended scope-mismatch reasons covered by declared-changes.json."""
    if not isinstance(reason, str):
        return False
    if reason.startswith((
        'data-only night: the candidate differs from the live release in ',
        'data-only night: the candidate names no ',
        'data-only night: the live release keeps no ',
        'data-only night: the candidate read no receipt the live release did not',
    )):
        return True
    prefix, suffix = 'automatic causes: ', ' differences are not additions the traced proof reads, so it ran no check'
    if reason.startswith(prefix) and reason.endswith(suffix) and reason[len(prefix):-len(suffix)].isdigit():
        return True
    for gid in declared_gids:
        if (reason.startswith(f'data-only night: {gid} (')
                and not gid.startswith('recordings.parquet|added keys|')
                and (reason.endswith(' is not a difference new receipts alone explain; it needs a cause record')
                     or (' removes more than the ' in reason and reason.endswith(' rows one unattended night may'))
                     or (' is more than the ' in reason and ' rows this night may add or change ' in reason))):
            return True
        if reason.startswith(f'automatic causes: {gid} (') and reason.endswith(' is not an addition that can be traced'):
            return True
    for file_name in declared_files:
        if (reason.startswith(f'data-only night: {file_name} moves ')
                and ' rows across its groups, more than the ' in reason
                and ' this night may ' in reason):
            return True
    return False


def require_release_gates(base_dir, candidate_dir, causes, *, report_path, evidence_base=None, evidence_candidate=None, history=(),
                          automatic=None, declared_changes=None, relationship_invariants=None):
    """Write the comparison report, then refuse on any gate 1 or gate 2 finding.

    `automatic(report)` (ct-ud0b), when given, returns (entries, reasons) for an addition-only
    difference; its entries join the recorded causes for groups the record does not name.
    """
    import inspect
    from viewer_publication import release_comparison as _rc
    report_path = Path(report_path)
    if base_dir is None:
        report = dict(base_release=None, gates='vacuous: no live release to compare with', reasons=[])
        report_path.write_text(json.dumps(report, indent=1) + '\n')
        return report
    if _rc.compare is _rc._DEFAULT_COMPARE:
        report, diff = _rc._compare_with_diff(
            base_dir, candidate_dir, evidence_base=evidence_base, evidence_candidate=evidence_candidate, history=history
        )
    else:
        report, diff = _rc.compare(
            base_dir, candidate_dir, evidence_base=evidence_base, evidence_candidate=evidence_candidate, history=history
        ), None
    explicit_causes = causes is not None
    auto_entries = []
    try:
        if automatic is not None:
            params = inspect.signature(automatic).parameters
            accepts_diff = 'diff' in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            auto_entries, report['automatic_reasons'] = (
                automatic(report, diff=diff) if (diff is not None and accepts_diff) else automatic(report)
            )
            if auto_entries:
                named = {e['id'] for e in (causes or {}).get('groups', [])}
                causes = dict(causes or dict(version=1, base_release_id=report['base_release'],
                                              candidate_release_id=report['candidate_release'], groups=[]))
                causes['groups'] = [*causes['groups'], *(e for e in auto_entries if e['id'] not in named)]
                report['automatic_causes'] = auto_entries
    finally:
        if diff is not None:
            diff.con.close()
    declared_reasons = []
    declared_covered = False
    declared_gids, declared_files = set(), set()
    if declared_changes is not None:
        bound_ok = causes is None or (causes.get('base_release_id'), causes.get('candidate_release_id')) == (
            report['base_release'], report['candidate_release'])
        covered = {e['id'] for e in (causes or {}).get('groups', [])} if bound_ok else set()
        uncovered = [g for g in report.get('failing', []) if group_id(g) not in covered]
        decl_entries, declared_reasons, decl_summary = evaluate_declared_changes(
            report, declared_changes, live_release_id=report['base_release'],
            relationship_invariants=relationship_invariants, failing_groups=uncovered if bound_ok else None,
        )
        if decl_summary['matched'] or decl_summary['ignored_superseded'] or declared_reasons:
            report['declared_changes'] = decl_summary
        matched_verified = [m for m in decl_summary['matched'] if m.get('verified')]
        if (decl_entries or matched_verified) and not declared_reasons and bound_ok:
            if decl_entries:
                causes = dict(causes or dict(version=1, base_release_id=report['base_release'],
                                              candidate_release_id=report['candidate_release'], groups=[]))
                causes['groups'] = [*causes['groups'], *(e for e in decl_entries if e['id'] not in covered)]
            declared_covered = True
            declared_gids = {e['id'] for e in decl_entries} | {m['id'] for m in matched_verified}
            declared_files = {gid.split('|', 1)[0] for gid in declared_gids}
    report['reasons'], report['named_corrections'] = verdict(report, causes)
    if declared_covered and report['reasons']:
        declared_covered = False
    if declared_reasons:
        report['reasons'] = [*report['reasons'], *(r for r in declared_reasons if r not in report['reasons'])]
    proven_entries = report['link_rule'].get('proven_corrections', [])
    report['proven_corrections'] = {
        kind: dict(proven=len(keys), keys=keys)
        for kind in CORRECTED
        for keys in [sorted({p['key'] for p in proven_entries if p['kind'] == kind})]
    }
    if not explicit_causes:
        # A verified comparison group can still be outside the unattended policy, and a re-fetch
        # group with neither automatic capture verification nor a cause record must not pass (ct-xyo9).
        # Matching declared-changes.json entries only supersede data-only/unattended scope-mismatch
        # refusals when automatic returned no entries; non-scope refusals and ct-xyo9 checks still run.
        if automatic is not None and not (declared_covered and not auto_entries):
            auto_reasons = report.get('automatic_reasons', [])
            report['reasons'] = [*report['reasons'], *(r for r in auto_reasons if r not in report['reasons'])]
        else:
            if automatic is not None:
                blocked_auto = [
                    r for r in report.get('automatic_reasons', [])
                    if not _is_declared_overrideable_auto_reason(r, declared_gids, declared_files)
                ]
                report['reasons'] = [*report['reasons'], *(r for r in blocked_auto if r not in report['reasons'])]
            refetch = [dict(g, file=name) for name, facts in report['files'].items()
                       for g in facts['groups'] if g.get('refetch_only')]
            gate_reasons = [
                f'comparison: re-fetch group {group_id(g)} ({g["count"]}) requires automatic capture verification or a cause record'
                for g in refetch]
            if any(g['group'] == 'added keys' for g in report['files'].get('recordings.parquet', {}).get('groups', ())):
                gate_reasons.append('comparison: added recordings require page and receipt verification or a cause record')
            report['reasons'] = [*report['reasons'], *(r for r in gate_reasons if r not in report['reasons'])]
    report_path.write_text(json.dumps(report, indent=1, default=str) + '\n')
    # ct-rhqw: the morning report, written once the night's outcome is known.
    write_meeting_updates(report, base_dir, candidate_dir, report_path.parent, refused=report['reasons'])
    if report.get('failing') or report['reasons']:
        from viewer_publication.release_review import render_review_summary, write_review_samples
        samples = write_review_samples(report, base_dir, candidate_dir, report_path.parent / 'release-gate-samples.json')
        (report_path.parent / 'release-gate-summary.md').write_text(
            render_review_summary(report, samples=samples, record=causes)
        )
    if report['reasons']:
        # Why no automatic rule took the night comes first: the per-group lines below follow from it.
        auto_first = [
            r for r in (report.get('automatic_reasons', []) if not explicit_causes else [])
            if not declared_covered or r in report['reasons']
        ]
        auto_seen = set(auto_first)
        raise ValueError('Release gates refused (report ' + str(report_path) + '):\n' + '\n'.join(
            [*auto_first, *(r for r in report['reasons'] if r not in auto_seen)]))
    return report


def render_notes(causes, base_dir, candidate_dir, *, report=None):
    """Release notes from the accepted cause record and the candidate's ledger: one source each."""
    candidate = json.loads((Path(candidate_dir) / 'manifest.json').read_text())['release_id']
    base = json.loads((Path(base_dir) / 'manifest.json').read_text())['release_id']
    if (causes['base_release_id'], causes['candidate_release_id']) != (base, candidate):
        raise ValueError('Cause record is bound to other releases')
    if report is not None and (report.get('base_release'), report.get('candidate_release')) != (base, candidate):
        raise ValueError('Comparison report is bound to other releases')
    ledger = Path(candidate_dir) / 'retired_links.parquet'
    retired = pq.read_table(ledger, columns=['successor_key']) if ledger.exists() else RETIRED.empty_table()
    redirected = len(retired) - retired['successor_key'].null_count
    removed = retired['successor_key'].null_count
    lines = [f'# Release {candidate[:12]}', '', f'- Release: `{candidate}`', f'- Previous release: `{base}`', '']
    identifiers = causes.get('notes', {}).get('identifiers', [])
    if identifiers:
        lines += ['## Identifiers', '']
        lines += [f'- {item["statement"]} ({item["decision"]})' for item in identifiers]
        lines.append('')
    lines += ['## Links', '', f'{redirected} link keys from earlier releases now redirect to their current document. '
              f'{removed} show a removal notice. 0 vanish.', '']
    org_path = Path(candidate_dir) / 'organizations.parquet'
    w_org_path = Path(candidate_dir) / 'witness_organizations.parquet'
    if org_path.exists() and w_org_path.exists():
        witness_path = Path(candidate_dir) / 'witnesses.parquet'
        if witness_path.exists():
            w_tbl = pq.read_table(witness_path, columns=['witness_key', 'superseded_by'])
            canonical_keys = {
                wk for wk, sup in zip(w_tbl['witness_key'].to_pylist(), w_tbl['superseded_by'].to_pylist())
                if wk is not None and sup is None
            }
            total_apps = len(canonical_keys)
        else:
            canonical_keys = None
            total_apps = 0
        wo_tbl = pq.read_table(w_org_path, columns=['witness_key'])
        linked_keys = {wk for wk in wo_tbl['witness_key'].to_pylist() if wk is not None}
        if canonical_keys is not None:
            linked_keys &= canonical_keys
        linked_apps = len(linked_keys)
        org_count = pq.read_metadata(org_path).num_rows
        share_pct = f'{(100.0 * linked_apps / total_apps):.1f}%' if total_apps else '0.0%'
        red_path = Path(candidate_dir) / 'organization_redirects.parquet'
        by_cause: dict[str, int] = {}
        if red_path.exists():
            r_tbl = pq.read_table(red_path, columns=['event'])
            for ev in r_tbl['event'].to_pylist():
                key = str(ev or 'unknown')
                by_cause[key] = by_cause.get(key, 0) + 1
        cause_summary = ', '.join(f'{k}: {by_cause[k]}' for k in sorted(by_cause)) if by_cause else 'none'
        lines += [
            '## Organizations', '',
            f'{org_count} organizations published; {linked_apps} of {total_apps} canonical appearances '
            f'({share_pct}) linked to an organization. Retired organization IDs by cause: {cause_summary}.',
            '',
        ]
    corrections = causes.get('corrections', [])
    named_keys = {(c['kind'], c['key'], c['live_body']) for c in corrections}
    proven_list = []
    if report is not None:
        proven_list = [p for p in report.get('link_rule', {}).get('proven_corrections', [])
                       if 'decision_id' in p and 'decided_at' in p
                       and (p['kind'], p['key'], p['live_body']) not in named_keys]
    else:
        corr_path = Path(candidate_dir) / 'corrections.parquet'
        if corr_path.exists() and pq.read_metadata(corr_path).num_rows > 0:
            from viewer_publication.release_comparison import link_rule_only
            proven_list = [p for p in link_rule_only(base_dir, candidate_dir).get('proven_corrections', [])
                           if (p['kind'], p['key'], p['live_body']) not in named_keys]
    if proven_list:
        lines += [f'{len(proven_list)} keys and addresses now answer another file on purpose, proven from published '
                  '`corrections.parquet` rejection records (ct-faan):', '',
                  '| Kind | Key | Live file | Now | Decision | Decided at |', '| --- | --- | --- | --- | --- | --- |']
        lines += [f'| {p["kind"]} | `{p["key"]}` | `{p["live_body"][:12]}` | `{p["candidate_body"][:12]}` | `{p["decision_id"]}` | '
                  f'{p["decided_at"]} |' for p in proven_list]
        lines.append('')
    if corrections:
        description = (f'{len(corrections)} reviewed download corrections. Withdrawn primary copies are marked below.'
                       if any(c['candidate_body'] is None for c in corrections) else
                       f'{len(corrections)} corrections (keys and addresses that now answer another file on purpose), '
                       'each named in the reviewed cause record with both files (ct-4nax):')
        lines += [description, '',
                  '| Kind | Key | Live file | Now | Decision | Tickets |', '| --- | --- | --- | --- | --- | --- |']
        lines += [f'| {c["kind"]} | `{c["key"]}` | `{c["live_body"][:12]}` | '
                  f'{", ".join(f"`{b[:12]}`" if b else "No usable primary" for b in _wanted_bodies(c))} | {c["decision"]} | '
                  f'{", ".join(c["tickets"])} |' for c in corrections]
        lines.append('')
    lines += ['## Row changes', '', '| File | Group | Cause | Count | Disposition | Tickets |', '| --- | --- | --- | --- | --- | --- |']
    for entry in causes['groups']:
        file, group, _ = entry['id'].split('|', 2)
        lines.append(f'| `{file}` | {group} | {entry["cause"]} | {entry["count"]} | {entry["disposition"]} | {", ".join(entry.get("tickets", []))} |')
    return '\n'.join(lines) + '\n'


def review_candidate(publish_spec, base, work):
    """Check producer provenance and the reviewed differences against the current archive."""
    from congress_shared.storage import connect_r2
    from docspec_client.client import NativeDatasets
    from viewer_publication.archive_publish import read_pointer
    from viewer_publication.archive_publish_job import check_candidate_inputs, load_spec, publication_configuration

    spec = load_spec(publish_spec)
    if spec.get('status') == 'blocked':
        raise ValueError(spec['reason'])
    config = spec['_model']['engine_config']
    bucket = spec['bucket']
    _, _, endpoint, _ = publication_configuration(config, bucket=bucket)
    client = connect_r2(bucket=bucket, endpoint_url=endpoint, retries={'total_max_attempts': 1})
    work.mkdir(parents=True, exist_ok=False)
    live, etag = read_pointer(client, bucket=bucket)
    base_id = json.loads((base / 'manifest.json').read_text())['release_id']
    if live is None or live['release_id'] != base_id:
        raise ValueError('Review base differs from the current live archive')
    fetch_release(client_reader(client, bucket, base_id), base_id, base)
    with NativeDatasets.from_config(config) as engine:
        engine.verify_runtime()
        proof = check_candidate_inputs(spec, client=client, engine=engine, work=work / 'producers')
    (work / 'producer-proof.json').write_text(json.dumps(proof, indent=2) + '\n')
    expected = spec['run'].get('expected_release_id')
    if expected and expected != proof['candidate_release']:
        raise ValueError('Reviewed candidate differs from expected publication release')
    causes = load_causes(spec['release_causes']) if 'release_causes' in spec else None
    report = require_release_gates(base, Path(spec['_model']['output']), causes, report_path=work / 'release-gate.json')
    if report['candidate_release'] != proof['candidate_release'] or read_pointer(client, bucket=bucket) != (live, etag):
        raise ValueError('Candidate or live archive changed during review')
    result = dict(candidate_release=report['candidate_release'], base_release=base_id, base_etag=etag,
                  producer_proof='producer-proof.json', release_gate='release-gate.json')
    (work / 'reviewed.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    fetch = commands.add_parser('fetch', help='copy a published release from the public origin')
    fetch.add_argument('--origin', required=True)
    fetch.add_argument('--release', required=True)
    fetch.add_argument('--out', type=Path, required=True)
    fetch.add_argument('--names', nargs='*')
    fetch.add_argument('--candidate', type=Path, help='skip downloading files unchanged from this candidate release directory')
    fetch.add_argument('--include-search-index', action='store_true', help='also download search_index.sqlite when --names is omitted')
    check = commands.add_parser('compare', help='the publish-path gates, offline, with no status write')
    check.add_argument('--base', type=Path, required=True)
    check.add_argument('--candidate', type=Path, required=True)
    check.add_argument('--causes', type=Path)
    check.add_argument('--evidence-base')
    check.add_argument('--evidence-candidate')
    check.add_argument('--output', type=Path, required=True)
    ready = commands.add_parser('ready', help='verify producer provenance and the reviewed differences against the live archive')
    ready.add_argument('--publish-spec', type=Path, required=True, help='resolved publication spec for the completed frozen model')
    ready.add_argument('--base', type=Path, required=True, help='retained live archive directory')
    ready.add_argument('--work', type=Path, required=True, help='fresh folder for review receipts')
    notes = commands.add_parser('notes', help='render docs/releases/<date>-<candidate12>.md')
    notes.add_argument('--causes', type=Path, required=True)
    notes.add_argument('--base', type=Path, required=True)
    notes.add_argument('--candidate', type=Path, required=True)
    notes.add_argument('--report', type=Path, help='precomputed comparison report JSON to avoid re-running the link rule')
    notes.add_argument('--output-dir', type=Path, default=ROOT / 'docs/releases')
    args = parser.parse_args(argv)
    try:
        if args.command == 'ready':
            print(json.dumps(review_candidate(args.publish_spec, args.base, args.work)))
            return 0
        if args.command == 'fetch':
            fetch_release(origin_reader(args.origin, args.release), args.release, args.out, args.names,
                          candidate_dir=args.candidate, include_search_index=args.include_search_index)
            print(args.out)
            return 0
        if args.command == 'compare':
            causes = None
            if args.causes:
                from congress_api.retention.provenance import file_pin
                causes = load_causes(dict(path=str(args.causes), **file_pin(args.causes)))
            report = require_release_gates(args.base, args.candidate, causes, report_path=args.output,
                                           evidence_base=args.evidence_base, evidence_candidate=args.evidence_candidate)
            waived = ', '.join(f'{n["waived"]} {kind}' for kind, n in report.get('named_corrections', {}).items() if n['waived'])
            proven = ', '.join(f'{n["proven"]} {kind}' for kind, n in report.get('proven_corrections', {}).items() if n['proven'])
            notes_parts = ([f'proven corrections let through {proven}'] if proven else []) + (
                [f'named corrections let through {waived}'] if waived else []
            )
            print('release gates passed' + ('; ' + '; '.join(notes_parts) if notes_parts else ''))
            return 0
        from congress_api.retention.provenance import file_pin
        causes = load_causes(dict(path=str(args.causes), **file_pin(args.causes)))
        report = json.loads(args.report.read_text()) if args.report else None
        text = render_notes(causes, args.base, args.candidate, report=report)
        target = args.output_dir / f'{date.today().isoformat()}-{causes["candidate_release_id"][:12]}.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        print(target)
        return 0
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

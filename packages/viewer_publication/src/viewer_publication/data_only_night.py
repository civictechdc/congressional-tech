"""Gate 1 for a night on which only the data moved (ct-pz32, owner decision 2026-11-17).

A release is a function of its definition and its inputs. Every release keeps both in its input
record: the semantic profile (SQL, registries, parser, engine and writer pins, model code hashes),
the reference-entity digests, the decision records' ETags, and the inputs no profile names
(`unprofiled_inputs`: every producer's current version, the committed job specs' pins). When the
candidate's are all equal to the live release's and its receipt set only grew, nothing but the new
receipts can explain a difference. Such a night needs no cause record. A night that changed code,
a parser, a pin or a decision is not this night: it needs the traced proof or a record.

This rule decides only a night the traced addition proof (`release_gate.automatic_causes`) cannot
read, one with a changed or removed row. That proof stops on such a night before any check, so
nothing here stands in for a check that ran and refused. An additions-only night stays with it.

The caps are tripwires, not proof. They stop a night that moved more than its new receipts can
explain, which is how a publisher serving wrong pages, or the right code reading the wrong table,
would look. The caps scale with the receipts new to the release. An untraced group may move
at most 2% of its file, subject to the small-group floor.
An added recording without an event must trace to a new page receipt even below that cap.
These proven keys keep the receipt and whole-file limits. Measured on three capture
nights with gate reports:

    night (candidate)            new receipts   largest group     largest file total
    2026-11-13 (4b9a7bd126cc)    about 1,027    2,921 (2.8 each)   6,804 (6.6 each)
    2026-11-17 (c998ffa0766f)    1,173          2,468 (2.1 each)   4,945 (4.2 each)
    2026-11-17 (2ec7ae83a852)    1,775          6,489 (3.7 each)  18,481 (10.4 each)

The only unverified removals were the fetch queue's, at most 0.056% of it; the third night also
re-keyed six people, which the comparison verified. Outside the queue the most a column lost was
0.39% of its values. The candidate that lost every html_metadata reading (08c465599d7b,
2026-11-16) emptied whole columns of 2,561 to 12,587 values, which the column tripwire stops at
any size; its changed groups moved 3.9% to 25% of detail.parquet, above the 2% ceiling.

Cannot see: wrong but non-null content served at an ordinary volume, such as an error page's
title on a few thousand re-fetched documents (the archive records what was published); a column
of fewer values than the loss floor emptied whole; small losses that add up night after night,
since each night is measured against the release before it; parser code changed with no version
bump, or a lake table rewritten at an unchanged version, which no gate here pins; a difference
the comparison cannot see. The traced proof's per-document caps on link keys and addresses do
not apply on this path. The link rule, the model's invariants and completeness
checks, and the contract and canary gates run as on any night.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
import re

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
BATCH_RECEIPT_KEY_RE = re.compile(r'-batch-(\d{6,})\.jsonl\.gz$')
CONGRESS_MEETING_RECEIPT_PREFIX = 'receipts/congress/meetings/'
CONGRESS_MEETING_DETAIL_RE = re.compile(
    r'^https://api\.congress\.gov/v3/committee-meeting/[0-9]+/(?:house|senate|joint|nochamber)/([0-9]+)/?(?:\?[^#]*)?$',
    re.I,
)
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
GROUP_SHARE, GROUP_FLOOR = 0.02, 50
GROUP_ROWS_PER_RECEIPT, FILE_ROWS_PER_RECEIPT = 5, 15
REMOVAL_SHARE = 0.0025
DOCUMENT_FILES, REMOVED_DOCUMENTS = {'detail.parquet', 'list.parquet', 'links.parquet'}, 5
COLUMN_LOSS_SHARE, COLUMN_LOSS_FLOOR = 0.05, 50
# The fetch queue's own columns turn over by design: a queued address that is fetched leaves
# with its whole linked_from list (5.8% of that column's values on 2026-11-17 in run 44065807228,
# 1.3% on 2026-11-13). The queue is bounded by its row caps above, not by the column tripwire.
QUEUE_FILE = 'url_state.parquet'
# The shapes a capture night's own receipts produce, from both measured nights and the 2026-11-13
# record: rows, keys and addresses added, and a value changed on a matched key. Anything else the
# comparison leaves unverified is for a person: a removal, a link whose file became an alternate
# (ct-4qld), a defect, a flag, a whole file.
EXPLAINABLE = {'added rows', 'added keys', 'added URLs', 'keys new', 'new URLs'}
# By id, the two groups no proof covers that the three latest capture-night records (750a2a24d00a
# into 6c46b8f7a606, 55c14dcda87a into 4b9a7bd126cc, 4b9a7bd126cc into 6ac86c21b373) and both
# measured nights all carry: a rewritten recoveries file with no differing row, and queued URLs
# replaced by their fetches.
RECURRING_UNEXPLAINED = {'recoveries.parquet|changed bytes, no key or value difference found|unexplained',
                         'url_state.parquet|removed URLs|unexplained'}
SAME_INPUTS = ('profile', 'entity_digests', 'provenance', 'unprofiled_inputs')
# Pages one night may capture again with new bytes; a site-wide template change would exceed it.
RECAPTURED_PAGES = 100
REMOVED_RECORDING_MATCHES = 20
# Run 44737429192 attributed at most four unlinked videos to one committee receipt.
UNLINKED_PER_RECEIPT = 20
UNREADABLE_RECORDS = 100
AUTOMATED_UNREADABLE_PRODUCERS = frozenset({
    'appearance_records', 'body_text', 'committee_records', 'filename_readings',
    'meeting_records', 'playlist_records', 'readings', 'transcript_headings', 'video_records',
})
UNLINKED_RECORDINGS_ID = 'recordings.parquet|added keys|empty event_ids; source not traced'
RECORDING_MATCH_REMOVAL_ID = 'recording_matches.parquet|removed keys|no evidence given'
# A page: saved as HTML, with a title read from the page itself. A PDF's title is its listing's
# link text, which does not change when the file is replaced, so an equal title proves nothing.
PAGE_MEDIA, PAGE_TITLES = 'text/html', {'page_title', 'page_heading'}
LINK_FINDINGS = (('link_key', '', 'link key'), ('lookup_key', 'lookup_', 'lookup key'), ('address', 'address_', 'address'))
DATA_ONLY_CAUSE = ("data-only night: built by the live release's definition and pinned inputs from a receipt set "
                   'that only grew; not traced to individual receipts (automatic, ct-pz32)')


def _provenance_compatible(candidate_prov, live_prov):
    """Decision provenance must match; receipt-bound qualification and automated unreadable provenance may only grow."""
    if candidate_prov == live_prov:
        return True
    if not isinstance(candidate_prov, list) or not isinstance(live_prov, list):
        return False
    from viewer_publication.archive_model_job import provenance_etag_md5, provenance_record_kind

    def split_prov(items):
        other, append_only = [], {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('key'), str) or not isinstance(item.get('etag'), str):
                return None
            if provenance_record_kind(item['key']) in ('qualifications', 'unreadable'):
                try:
                    md5 = provenance_etag_md5(item['etag'])
                except ValueError:
                    return None
                if item['key'] in append_only and append_only[item['key']] != md5:
                    return None
                append_only[item['key']] = md5
            else:
                other.append(item)
        return other, append_only

    cand_split, live_split = split_prov(candidate_prov), split_prov(live_prov)
    if cand_split is None or live_split is None:
        return False
    cand_other, cand_append = cand_split
    live_other, live_append = live_split
    return cand_other == live_other and all(cand_append.get(k) == v for k, v in live_append.items())


def _unreadable_reasons(added_keys, cand_etags, unreadable_files):
    """Allow append-only, content-verified automated producer unreadable decisions up to UNREADABLE_RECORDS."""
    from congress_api.retention.provenance import validate_provenance
    from viewer_publication.archive_model_job import provenance_etag_md5

    by_key = {item['key']: item for item in (unreadable_files or ())
              if isinstance(item, dict) and isinstance(item.get('key'), str) and isinstance(item.get('path'), str)}
    missing = sorted(set(added_keys) - set(by_key))
    if missing:
        return [f'data-only night: added unreadable provenance lacks verified files ({missing[:3]})']
    total_rows = 0
    for key in sorted(added_keys):
        path = Path(by_key[key]['path'])
        if not path.is_file():
            return [f'data-only night: added unreadable provenance lacks verified files ({[key]})']
        raw = path.read_bytes()
        try:
            expected_md5 = provenance_etag_md5(cand_etags[key])
        except ValueError:
            return ['data-only night: added unreadable provenance bytes do not match candidate ETag']
        if hashlib.md5(raw).hexdigest() != expected_md5:
            return ['data-only night: added unreadable provenance bytes do not match candidate ETag']
        try:
            lines = [line for line in raw.decode('utf-8').splitlines() if line.strip()]
        except UnicodeDecodeError:
            return ['data-only night: added unreadable provenance contains invalid records']
        if not lines:
            return ['data-only night: added unreadable provenance contains invalid records']
        for line in lines:
            try:
                row = json.loads(line)
                validate_provenance('unreadable', row)
            except (ValueError, json.JSONDecodeError):
                return ['data-only night: added unreadable provenance contains invalid records']
            if row['supersedes'] is not None or row['reason'] == 'withdrawn':
                return ['data-only night: added unreadable provenance supersedes or withdraws a prior decision']
            if row['decided_by'] not in AUTOMATED_UNREADABLE_PRODUCERS:
                return ['data-only night: added unreadable provenance was not written by an automated producer']
            total_rows += 1
    if total_rows > UNREADABLE_RECORDS:
        return [f'data-only night: {total_rows} unreadable decisions were added, more than the {UNREADABLE_RECORDS} one unattended night may']
    return []


def _same_input(name, candidate_val, live_val):
    if name == 'provenance':
        return _provenance_compatible(candidate_val, live_val)
    return candidate_val == live_val


def _first_difference(candidate, live, path=''):
    """Where two input values first differ, by sorted key."""
    if isinstance(candidate, dict) and isinstance(live, dict):
        for key in sorted(set(candidate) | set(live)):
            if candidate.get(key) != live.get(key):
                return _first_difference(candidate.get(key), live.get(key), f'{path}.{key}' if path else str(key))
    return path


def _input_reasons(candidate, live_records):
    """Why no kept input of the live release has the candidate's definition and pinned inputs."""
    missing = [name for name in SAME_INPUTS if candidate.get(name) is None]
    if missing:
        return [f'data-only night: the candidate names no {", ".join(missing)}']
    differing = lambda entry: [name for name in SAME_INPUTS if not _same_input(name, candidate[name], entry['record'].get(name))]
    record = min(live_records, key=lambda entry: len(differing(entry)))['record']  # the nearest kept input
    kept = [name for name in SAME_INPUTS if record.get(name) is None]
    if kept:
        return [f'data-only night: the live release keeps no {", ".join(kept)} to compare with']
    return ['data-only night: the candidate differs from the live release in '
            + ', '.join(_first_difference(candidate[name], record[name], name) for name in SAME_INPUTS
                        if not _same_input(name, candidate[name], record[name]))]


def _count_receipt_file_records(read_receipt, key):
    """Count valid receipt JSON objects inside one gzipped receipt batch."""
    with gzip.open(BytesIO(read_receipt(key)), 'rt', encoding='utf-8') as stream:
        count = 0
        for line in stream:
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict) or not (
                (isinstance(obj.get('mode'), str) and bool(obj['mode'].strip()))
                or (isinstance(obj.get('record'), dict) and bool(obj['record']))
            ):
                raise ValueError(f'invalid receipt record in {key}')
            count += 1
    if count == 0:
        raise ValueError(f'empty receipt batch {key}')
    return count


def count_new_receipt_records(new_receipt_keys, read_receipt):
    """Count capture receipt records across new receipt keys.

    Legacy single-record receipts count as 1 without fetching objects; multi-line batched
    receipts (`*-batch-NNNNNN.jsonl.gz`) are read in parallel and validated so per-record
    caps scale with capture activity rather than batch file count.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from viewer_publication.release_gate import RECEIPT_FETCH_WORKERS

    keys = sorted(set(new_receipt_keys))
    batched = [key for key in keys if BATCH_RECEIPT_KEY_RE.search(key)]
    if not batched or read_receipt is None:
        return len(keys), []
    total = len(keys) - len(batched)
    reasons = []
    workers = min(RECEIPT_FETCH_WORKERS, len(batched))
    if workers <= 1:
        for key in batched:
            try:
                total += _count_receipt_file_records(read_receipt, key)
            except Exception as exc:
                reasons.append(f'data-only night: could not count receipt records in {key}: {exc}')
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_count_receipt_file_records, read_receipt, key): key for key in batched}
            for future in as_completed(futures):
                key = futures[future]
                try:
                    total += future.result()
                except Exception as exc:
                    reasons.append(f'data-only night: could not count receipt records in {key}: {exc}')
    return total, sorted(reasons)


def _group_reasons(report, new_receipts, *, proven_groups=frozenset(), receipt_unit='new receipts'):
    """Every difference a data night may not carry, then every cap it passes.

    All of the comparison's groups but the re-fetch ones are read, verified or not: a verified
    group is proven to be what it says, not to be small, and the traced proof stops on it too.
    """
    from viewer_publication.release_gate import group_id
    reasons, totals = [], {}
    for file, facts in report['files'].items():
        for group in (dict(g, file=file) for g in facts['groups'] if not g.get('refetch_only')):
            name, count, base = group_id(group), group['count'], facts['rows']['base']
            recurring = name in RECURRING_UNEXPLAINED or name in proven_groups
            if group['status'] != 'verified' and not recurring and (
                    group['status'] != 'unverified' or group.get('flag')
                    or not (group.get('value') or group['group'] in EXPLAINABLE)):
                reasons.append(f'data-only night: {name} ({count}) is not a difference new receipts alone explain; '
                               'it needs a cause record')
            elif count < 0:
                cap = REMOVED_DOCUMENTS if file in DOCUMENT_FILES else max(GROUP_FLOOR, int(base * REMOVAL_SHARE))
                if -count > cap:
                    reasons.append(f'data-only night: {name} ({count}) removes more than the {cap} rows one unattended night may')
            elif file == 'recordings.parquet' and group['group'] == 'added keys' and name in proven_groups:
                cap = GROUP_ROWS_PER_RECEIPT * new_receipts
                if count > cap:
                    reasons.append(f'data-only night: {name} ({count}) exceeds {cap} rows for {new_receipts} {receipt_unit}')
            else:
                cap = max(GROUP_FLOOR, min(int(base * GROUP_SHARE), GROUP_ROWS_PER_RECEIPT * new_receipts))
                if count > cap:
                    reasons.append(f'data-only night: {name} ({count}) is more than the {cap} rows this night may add or change '
                                   f'(the lesser of {GROUP_SHARE:.0%} of {base} and {GROUP_ROWS_PER_RECEIPT} for each of its '
                                   f'{new_receipts} {receipt_unit})')
            totals[file] = totals.get(file, 0) + abs(count)
    # A file's groups together: the same two bounds as one group, three times as wide.
    wider = FILE_ROWS_PER_RECEIPT // GROUP_ROWS_PER_RECEIPT
    for file, total in sorted(totals.items()):
        allowed = max(GROUP_FLOOR, min(int(report['files'][file]['rows']['base'] * GROUP_SHARE) * wider,
                                       FILE_ROWS_PER_RECEIPT * new_receipts))
        if total > allowed:
            reasons.append(f'data-only night: {file} moves {total} rows across its groups, more than the {allowed} this night may '
                           f'(the lesser of {GROUP_SHARE * wider:.0%} of the file and {FILE_ROWS_PER_RECEIPT} for each of its '
                           f'{new_receipts} {receipt_unit})')
    return reasons


def column_values(release):
    """Non-null leaf values per (file, column path), from Parquet footers alone.

    A null field, an empty list and a null parent all leave a leaf null, so a column emptied in
    any of those ways shows here. None where a footer keeps no null count.
    """
    import pyarrow.parquet as pq
    values = {}
    for path in sorted(Path(release).glob('*.parquet')):
        metadata = pq.ParquetFile(path).metadata
        for index in range(metadata.num_columns):
            chunks = [chunk for chunk in (metadata.row_group(group).column(index) for group in range(metadata.num_row_groups))
                      if chunk.num_values]  # an empty chunk holds no value and keeps no statistics
            counted = all(chunk.statistics is not None and chunk.statistics.has_null_count for chunk in chunks)
            values[path.name, metadata.schema.column(index).path] = (
                sum(chunk.num_values - chunk.statistics.null_count for chunk in chunks) if counted else None)
    return values


def _column_reasons(base_dir, candidate_dir):
    """A column that lost more of its values than a capture night loses, or that cannot be counted."""
    base, candidate = column_values(base_dir), column_values(candidate_dir)
    base_manifest_path = Path(base_dir) / 'manifest.json'
    cand_manifest_path = Path(candidate_dir) / 'manifest.json'
    if base_manifest_path.is_file() and cand_manifest_path.is_file():
        bm = {f['name']: f for f in json.loads(base_manifest_path.read_text()).get('files', [])}
        cm = {f['name']: f for f in json.loads(cand_manifest_path.read_text()).get('files', [])}
        for name, b_entry in bm.items():
            if not name.endswith('.parquet') or (Path(base_dir) / name).is_file():
                continue
            c_entry = cm.get(name)
            if (c_entry and c_entry.get('sha256')
                    and c_entry.get('sha256') == b_entry.get('sha256')
                    and c_entry.get('size') == b_entry.get('size')):
                for (cfile, col), val in candidate.items():
                    if cfile == name:
                        base[cfile, col] = val
    reasons = []
    for (file, column), held in sorted(base.items()):
        if file == QUEUE_FILE:
            continue
        now = candidate.get((file, column), 0)
        if held is None or now is None:
            reasons.append(f'data-only night: {file}:{column} keeps no null count, so its values cannot be compared')
        elif held - now > max(COLUMN_LOSS_FLOOR, int(held * COLUMN_LOSS_SHARE)):
            reasons.append(f'data-only night: {file}:{column} lost {held - now} of its {held} values, more than the '
                           f'{COLUMN_LOSS_SHARE:.0%} one unattended night may')
    return reasons, sum(file != QUEUE_FILE for file, _ in base)


def recaptured_pages(rule, base_dir, candidate_dir, *, new_receipts, trace, read_receipt):
    """Corrections a night proves for itself: a page captured again at its own address.

    Owner decision 2026-11-17 (ct-pz32). The link rule reports each live link key, lookup key and
    address that would open another file, and leaves it to a named correction (ct-4nax). A page
    whose publisher changed its bytes is the ordinary case: run 44087092120 stopped on one House
    event page whose only change was the site's latest-news sidebar. Its findings are proven, and
    need no person, when all of this holds:

    - the address answers exactly one candidate file, and each of the page's link and lookup keys
      moves from the same live file to that same file;
    - a raw receipt line outside the live release's receipt set stored that file for that address
      at HTTP 200 (`trace` finds the lines holding the body, `read_receipt` reads them from raw);
    - both files are HTML pages whose title is read from the page itself, and that title is the
      same, and not empty, in both releases.

    A changed title (an error page, another event), a file that is not a page (a replaced PDF keeps
    its listing's title), a body no new receipt stored, or a key that moves somewhere else leaves
    the finding to a person. Returns (proven entries for the link
    rule's `proven_corrections`, reasons, facts). O(pages) receipt reads and one capture scan.
    Cannot see: a publisher that changed the body under an unchanged title.
    """
    import pyarrow.parquet as pq
    from viewer_publication.release_gate import _fetch_receipt_lines
    reasons = [f"data-only night: {rule[prefix + 'changed'] - len(rule[prefix + 'changed_answers'])} live {what}s that answer "
               "another file are beyond the report's sample, so nothing can prove them"
               for _, prefix, what in LINK_FINDINGS if rule[prefix + 'changed'] > len(rule[prefix + 'changed_answers'])]
    pages = [a for a in rule['address_changed_answers']
             if len(a['candidate_rows']) == 1 and len(a['candidate_bodies']) == 1 and a['candidate_bodies'][0]]

    release_facts = {}
    manifests = {}

    def _manifest_entries(directory):
        d = Path(directory)
        if d not in manifests:
            mpath = d / 'manifest.json'
            manifests[d] = ({f['name']: f for f in json.loads(mpath.read_text()).get('files', [])}
                            if mpath.is_file() else {})
        return manifests[d]

    def _resolve_release_file(release, name):
        path = Path(release) / name
        if path.is_file():
            return path
        other = Path(candidate_dir) if Path(release) == Path(base_dir) else Path(base_dir)
        peer_path = other / name
        if peer_path.is_file():
            entry = _manifest_entries(release).get(name)
            peer = _manifest_entries(other).get(name)
            if (entry and peer and peer.get('sha256')
                    and peer.get('sha256') == entry.get('sha256')
                    and peer.get('size') == entry.get('size')):
                return peer_path
        return path

    def _load_release(release):
        key = Path(release)
        if key not in release_facts:
            titles = pq.read_table(_resolve_release_file(key, 'list.parquet'), columns=['title'])['title']
            detail = pq.read_table(_resolve_release_file(key, 'detail.parquet'), columns=['title_source', 'saved_media_type'])
            release_facts[key] = (titles, detail['title_source'], detail['saved_media_type'])
        return release_facts[key]

    def facts_of(release, row):
        """(title, where the title came from, saved media type) of one document row."""
        titles, sources, media_types = _load_release(release)
        if isinstance(row, int) and 0 <= row < len(titles) and row < len(sources):
            return (titles[row].as_py(), sources[row].as_py(), media_types[row].as_py())
        return (None, None, None)

    lines = trace({a['candidate_bodies'][0][:16] for a in pages}) if pages else []
    page_checks = []
    wanted_receipts = defaultdict(set)
    lines_by_body = defaultdict(list)
    for row in lines:
        if row['receipt_key'] in new_receipts:
            lines_by_body[row['sha']].append(row)
    for answer in pages:
        address, body = answer['key'], answer['candidate_bodies'][0]
        old, new = facts_of(base_dir, answer['live_row']), facts_of(candidate_dir, answer['candidate_rows'][0])
        is_page = old == new and bool(old[0]) and old[1] in PAGE_TITLES and old[2] == PAGE_MEDIA
        page_checks.append((answer, address, body, old, is_page))
        if is_page:
            for row in lines_by_body.get(body, ()):
                line_no = row['receipt_line']
                if isinstance(line_no, int) and line_no >= 1:
                    wanted_receipts[row['receipt_key']].add(line_no)
    fetched_lines = _fetch_receipt_lines(read_receipt, wanted_receipts, errors='replace') if wanted_receipts else {}
    parsed_lines = {}

    def stored(key, line):
        """The raw receipt line as (address, HTTP status, bodies it stored); each receipt read once."""
        if (key, line) not in parsed_lines:
            text = fetched_lines.get(key, {}).get(line) if isinstance(line, int) else None
            if text is None:
                parsed_lines[key, line] = (None, None, set())
            else:
                row = json.loads(text)
                row = row if 'captures' in row or not isinstance(row.get('record'), dict) else row['record']
                parsed_lines[key, line] = (
                    row.get('url'), row.get('http_status'), {c.get('sha256') for c in row.get('captures') or []}
                )
        return parsed_lines[key, line]

    moved, recaptures = {}, []
    for answer, address, body, old, is_page in page_checks:
        if not is_page:
            continue
        def stores(row):
            url, status, bodies = stored(row['receipt_key'], row['receipt_line'])
            return url == address and status == 200 and body in bodies
        receipt = next((row['receipt_key'] for row in lines_by_body.get(body, ()) if stores(row)), None)
        if receipt is not None:
            moved[answer['live_body']] = body
            recaptures.append(dict(address=address, live_body=answer['live_body'], candidate_body=body, receipt=receipt, title=old[0]))
    proven = []
    for kind, prefix, what in LINK_FINDINGS:
        for answer in rule[prefix + 'changed_answers']:
            shown = [answer['candidate_body']] if kind == 'link_key' else answer['candidate_bodies']
            if answer['live_body'] in moved and shown == [moved[answer['live_body']]]:
                proven.append(dict(kind=kind, key=answer['key'], live_body=answer['live_body'], candidate_body=shown[0]))
            elif shown == [None]:
                reasons.append(f"data-only night: live {what} {answer['key']} would lose its primary download; "
                               'it needs a named withdrawal')
            else:
                reasons.append(f"data-only night: live {what} {answer['key']} would open another file, and it is not a page captured "
                               'again at its own address under its own unchanged title; it needs a named correction')
    if len(recaptures) > RECAPTURED_PAGES:
        reasons.append(f'data-only night: {len(recaptures)} pages were captured again with new bytes, more than the '
                       f'{RECAPTURED_PAGES} one unattended night may')
    return proven, reasons, dict(recaptures=recaptures)


def _link_reasons(rule, link_proof, new):
    """(reasons, proven corrections, facts) for the link rule on a data night.

    A key that vanishes, dangles, is retired while published or is demoted to an alternate, and a
    check that could not run, stop any night. A key that would open another file stops it unless
    `link_proof` proves it.
    """
    hard = [f'{rule[name]} {name}' for name in ('missing', 'dangling', 'published_and_retired', 'demoted') if rule.get(name)]
    hard += [f'unchecked: {item}' for item in rule.get('unchecked') or []]
    changed = any(rule.get(prefix + 'changed') for _, prefix, _ in LINK_FINDINGS)
    if hard or (not changed and not rule['ok']):
        return [f"data-only night: the link rule failed ({', '.join(hard) or 'not ok'})"], [], {}
    if not changed:
        return [], [], {}
    if link_proof is None:
        return ['data-only night: the link rule failed (live keys would open another file, and they were not examined)'], [], {}
    proven, reasons, facts = link_proof(rule, new)
    return reasons, proven, facts


def _recording_events(directory):
    """Map recorded video keys to their events. None means the release cannot supply the proof."""
    import pyarrow.parquet as pq
    path = Path(directory) / 'recordings.parquet'
    columns = ['video_key', 'event_ids']
    if not path.is_file() or not set(columns) <= set(pq.read_schema(path).names):
        return None
    return {row['video_key']: set(row['event_ids'] or ()) for row in pq.read_table(path, columns=columns).to_pylist()}


def _meeting_videos(directory, events):
    """The video keys the publisher lists for the meetings losing a generic page match."""
    import pyarrow.parquet as pq
    path = Path(directory) / 'meetings.parquet'
    if not events or not path.is_file() or not {'event_id', 'videos'} <= set(pq.read_schema(path).names):
        return {}
    meetings = pq.read_table(path, columns=['event_id', 'videos'], filters=[('event_id', 'in', sorted(events))])
    return {r['event_id']: {v['video_key'] for v in r['videos'] or () if v and v.get('video_key')}
            for r in meetings.to_pylist()}


def _parse_utc_us(value):
    """Parse an explicit timezone-aware ISO-8601 timestamp into UTC epoch microseconds, else None."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        return None
    return int((dt.astimezone(timezone.utc) - EPOCH) // timedelta(microseconds=1))


def _verified_congress_meeting_videos(body, event_id):
    """Return verified video keys from a raw Congress.gov committee-meeting detail body, else None."""
    from viewer_publication.recording_pages import video_keys
    stripped = body.lstrip()
    if stripped.startswith(b'\xef\xbb\xbf'):
        stripped = stripped[3:].lstrip()
    if stripped.startswith(b'<'):
        from congress_api.parsers.congress import meeting_from_xml, parse_congress_xml
        try:
            meeting = meeting_from_xml(parse_congress_xml(stripped)).source_dict()
        except Exception:
            return None
        if not isinstance(meeting, dict) or str(meeting.get('eventId')) != str(event_id):
            return None
        videos = meeting.get('videos')
        if videos is None:
            return frozenset()
        if not isinstance(videos, list):
            return None
        return frozenset(video_keys(v['url'] for v in videos if isinstance(v, dict) and isinstance(v.get('url'), str)))
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    meeting = payload.get('committeeMeeting') if isinstance(payload, dict) else None
    if not isinstance(meeting, dict) or str(meeting.get('eventId')) != str(event_id):
        return None
    videos = meeting.get('videos')
    if videos is None:
        return frozenset()
    if not isinstance(videos, list):
        return None
    return frozenset(video_keys(v['url'] for v in videos if isinstance(v, dict) and isinstance(v.get('url'), str)))


def _match_congress_detail_event(record):
    """Return event_id iff ``record`` targets one Congress.gov committee-meeting detail route."""
    url = record.get('url')
    req_url = record.get('requested_url')
    if url is not None and not isinstance(url, str):
        return None, None
    if req_url is not None and not isinstance(req_url, str):
        return None, None
    primary = url or req_url or ''
    if not primary:
        return None, None
    match = CONGRESS_MEETING_DETAIL_RE.fullmatch(primary)
    if match is None:
        return None, None
    ev = int(match.group(1))
    if url and req_url:
        req_match = CONGRESS_MEETING_DETAIL_RE.fullmatch(req_url)
        if req_match is None or int(req_match.group(1)) != ev:
            return None, None
    return ev, primary


def _scan_congress_meeting_receipt(read_receipt, key, wanted):
    """Stream one Congress.gov meeting receipt file, returning matching raw observations for ``wanted``."""
    raw = read_receipt(key)
    buf = BytesIO(raw)
    stream = (gzip.open(buf, 'rt', encoding='utf-8') if raw[:2] == b'\x1f\x8b'
              else TextIOWrapper(buf, encoding='utf-8'))
    hits = []
    with stream:
        for number, line in enumerate(stream, 1):
            stripped = line.strip()
            if not stripped:
                continue
            receipt = json.loads(stripped)
            if not isinstance(receipt, dict):
                raise ValueError(f'invalid receipt line in {key}:{number}')
            record = receipt if 'mode' in receipt else receipt.get('record')
            if (not isinstance(record, dict) or record.get('mode') != 'fetch'
                    or record.get('http_status') != 200
                    or record.get('outcome') not in ('stored', 'unchanged')):
                continue
            ev, url = _match_congress_detail_event(record)
            if ev is None or ev not in wanted:
                continue
            captures = receipt.get('captures') if 'captures' in receipt else record.get('captures')
            hits.append((ev, key, number, url, record.get('retrieved_at'), captures))
    return hits


def _publisher_meeting_receipts(events, new_receipts, read_receipt):
    """Read raw, digest-verified Congress.gov meeting detail bodies for ``events`` from ``new_receipts``.

    Fails closed: any unreadable/corrupt Congress.gov meeting receipt file invalidates the batch,
    only final non-member captures (`attempt == 0`, `member_path is None`) are accepted, and any
    equal-or-newer matching fetch line whose timestamp, capture, digest, or payload fails validation
    poisons that event so a stale earlier capture can never override it.
    """
    if not events or read_receipt is None:
        return {}
    wanted = {e for e in events if type(e) is int}
    if not wanted:
        return {}
    receipt_keys = sorted(k for k in new_receipts if isinstance(k, str) and k.startswith(CONGRESS_MEETING_RECEIPT_PREFIX))
    if not receipt_keys:
        return {}
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from viewer_publication.recording_pages import captured_body
    from viewer_publication.release_gate import RECEIPT_FETCH_WORKERS

    all_hits = []
    workers = min(RECEIPT_FETCH_WORKERS, len(receipt_keys))
    try:
        if workers <= 1:
            for key in receipt_keys:
                all_hits.extend(_scan_congress_meeting_receipt(read_receipt, key, wanted))
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_scan_congress_meeting_receipt, read_receipt, key, wanted) for key in receipt_keys]
                for future in as_completed(futures):
                    all_hits.extend(future.result())
    except Exception:
        return {}

    latest = {}
    poisoned = set()
    for ev, key, number, url, raw_retrieved_at, captures in all_hits:
        retrieved_us = _parse_utc_us(raw_retrieved_at)
        if retrieved_us is None:
            poisoned.add(ev)
            continue
        order = (retrieved_us, key, number)
        prev = latest.get(ev)
        if prev is not None and order < prev[0]:
            continue
        final_caps = [
            cap for cap in (captures if isinstance(captures, list) else ())
            if isinstance(cap, dict)
            and cap.get('attempt', 0) == 0 and type(cap.get('attempt', 0)) is int
            and cap.get('member_path') is None
        ]
        snap = None
        if len(final_caps) == 1 and final_caps[0].get('complete') is True:
            cap = final_caps[0]
            digest = cap.get('sha256')
            if isinstance(digest, str) and _HEX64_RE.fullmatch(digest) is not None:
                try:
                    body = captured_body(cap, read_receipt)
                    videos = _verified_congress_meeting_videos(body, ev)
                except Exception:
                    videos = None
                if videos is not None:
                    snap = dict(
                        receipt_key=key,
                        receipt_line=number,
                        body_sha256=digest,
                        retrieved_us=retrieved_us,
                        url=url,
                        videos=videos,
                    )
        latest[ev] = (order, snap)
    return {ev: snap for ev, (_, snap) in latest.items() if ev not in poisoned and snap is not None}


def _meeting_provenance(base_dir, candidate_dir, events):
    """Read optional `congress_gov_detail_observation` and `house_xml_updated` for ``events``."""
    import pyarrow.parquet as pq
    if not events:
        return {}
    wanted = sorted(events)
    out = {ev: {} for ev in wanted}
    for side, directory in (('base', base_dir), ('candidate', candidate_dir)):
        path = Path(directory) / 'meetings.parquet'
        if not path.is_file():
            continue
        names = set(pq.read_schema(path).names)
        cols = ['event_id']
        if 'congress_gov_detail_observation' in names:
            cols.append('congress_gov_detail_observation')
        if 'house_xml_updated' in names:
            cols.append('house_xml_updated')
        if len(cols) == 1:
            continue
        for row in pq.read_table(path, columns=cols, filters=[('event_id', 'in', wanted)]).to_pylist():
            ev = row.get('event_id')
            if ev not in out:
                continue
            if 'house_xml_updated' in row:
                out[ev][f'{side}_house_xml_updated'] = row['house_xml_updated']
            if side == 'base' and isinstance(row.get('congress_gov_detail_observation'), dict):
                read = row['congress_gov_detail_observation'].get('successful_read')
                if isinstance(read, dict) and read.get('body_sha256'):
                    out[ev]['base_sha'] = str(read['body_sha256']).lower()
                    out[ev]['base_retrieved_us'] = _parse_utc_us(read.get('retrieved_at'))
    return out


def _fresh_publisher_snapshot(snap, prov, *, require_house_xml_unchanged=False):
    """Check `snap` is strictly newer/distinct from `base`'s recorded Congress.gov read when present."""
    if snap is None:
        return False
    if prov:
        base_sha = prov.get('base_sha')
        if base_sha is not None:
            if snap['body_sha256'] == base_sha:
                return False
            base_us = prov.get('base_retrieved_us')
            if base_us is not None and snap['retrieved_us'] <= base_us:
                return False
        if (require_house_xml_unchanged
                and 'base_house_xml_updated' in prov
                and 'candidate_house_xml_updated' in prov
                and prov['base_house_xml_updated'] != prov['candidate_house_xml_updated']):
            return False
    return True


def _load_recording_matches(base_dir, candidate_dir):
    """Read `recording_matches.parquet` once per side when both files carry the required schema."""
    import pyarrow.parquet as pq
    base_rm_path = Path(base_dir) / 'recording_matches.parquet'
    cand_rm_path = Path(candidate_dir) / 'recording_matches.parquet'
    if not (base_rm_path.is_file() and cand_rm_path.is_file()):
        return None, None
    rm_cols = ['match_id', 'event_id', 'video_key', 'basis', 'decision', 'status', 'source_ref', 'note']
    for path in (base_rm_path, cand_rm_path):
        if not set(rm_cols).issubset(pq.read_schema(path).names):
            return None, None
    base_rows = {r['match_id']: r for r in pq.read_table(base_rm_path, columns=rm_cols).to_pylist() if r.get('match_id')}
    cand_list = pq.read_table(cand_rm_path, columns=rm_cols).to_pylist()
    return base_rows, cand_list


def _load_candidate_linked_matches(candidate_dir, linked):
    """Read only `candidate/recording_matches.parquet` rows for ``linked`` videos."""
    import pyarrow.parquet as pq
    path = Path(candidate_dir) / 'recording_matches.parquet'
    columns = ['event_id', 'video_key', 'basis', 'source_ref', 'decision', 'status']
    if not path.is_file() or not set(columns) <= set(pq.read_schema(path).names):
        return None
    names = set(pq.read_schema(path).names)
    read_cols = [*columns, 'note'] if 'note' in names else columns
    return pq.read_table(path, columns=read_cols, filters=[('video_key', 'in', sorted(linked))]).to_pylist()


def _meeting_update_event_ids(base_dir, candidate_dir):
    """Return matched Congress.gov `MEETING_UPDATE` event IDs matching `release_comparison.updated_meetings`."""
    if not ((Path(base_dir) / 'manifest.json').is_file() and (Path(candidate_dir) / 'manifest.json').is_file()):
        return set()
    from viewer_publication.release_comparison import Diff, updated_meetings
    d = Diff(Path(base_dir), Path(candidate_dir))
    try:
        if not updated_meetings(d):
            return set()
        return {row[0] for row in d.rows('SELECT event_id FROM meeting_update WHERE NOT added') if type(row[0]) is int}
    finally:
        d.con.close()


def _recording_match_replacements(base_dir, candidate_dir, base_rec, cand_rec, *, expected_removed, recaptures, new_receipts,
                                  publisher_receipts=None, meeting_prov=None, verified_publisher_removed=0,
                                  updated_events=None, base_rows=None, cand_list=None):
    """Prove removed recording matches replaced on a data-only night (ct-618r).

    A removed `recording_matches` row is proven only when `0 < expected_removed <= REMOVED_RECORDING_MATCHES`
    and every unverified removed row (`base_recording_matches` minus `candidate_recording_matches` on
    `match_id`, excluding `publisher_link` rows already verified by `MEETING_UPDATE`) has an active linked
    replacement on its event. Each removal must meet one of four conditions.
      1. `recaptured_page`: a `committee_page` match whose cited `committee_page:<live_body>` was proven
         recaptured at its own address under an unchanged HTML title (`live_body -> candidate_body`), and
         `event_id` now has a `committee_page` match citing `candidate_body`.
      2. `event_ids_replaced`: a `committee_page` match whose `video_key` changed `event_ids` in
         `recordings.parquet` to a non-empty set (never dropping the video to `[]`), and every added
         `event_id` on `video_key` is backed by a candidate `committee_page` match citing a newly added
         HTML body absent from `base` `detail.parquet`.
      3. `publisher_corroborated`: a generic single-day `committee_page` match lost its event to a video
         the publisher lists for the same meeting and a newly captured page confirms for that event.
      4. `publisher_listing_updated`: an unverified `publisher_link` (`meetings.videos`) match whose
         video left `meetings.videos` and is proven absent from a newly captured, digest-verified
         Congress.gov meeting detail receipt that explicitly lists a replacement video linked in
         `candidate`.
    Return None when any removed row lacks a replacement.
    """
    import pyarrow.parquet as pq
    if not (0 < expected_removed <= REMOVED_RECORDING_MATCHES):
        return None
    if base_rows is None or cand_list is None:
        base_rows, cand_list = _load_recording_matches(base_dir, candidate_dir)
        if base_rows is None or cand_list is None:
            return None
    cand_ids = {r['match_id'] for r in cand_list if r.get('match_id')}
    removed_ids = base_rows.keys() - cand_ids
    if len(removed_ids) > REMOVED_RECORDING_MATCHES:
        return None
    all_removed = [base_rows[mid] for mid in sorted(removed_ids)]
    non_publisher = [r for r in all_removed if r.get('basis') != 'publisher_link']
    if len(non_publisher) == expected_removed:
        removed = non_publisher
    elif verified_publisher_removed == 0 and len(all_removed) == expected_removed:
        removed = all_removed
    elif verified_publisher_removed > 0 and len(all_removed) == expected_removed + verified_publisher_removed:
        updated_evs = (
            {e for e in updated_events if type(e) is int}
            if updated_events is not None
            else _meeting_update_event_ids(base_dir, candidate_dir)
        )
        removed = [
            r for r in all_removed
            if not (r.get('basis') == 'publisher_link' and r.get('event_id') in updated_evs)
        ]
        if len(removed) != expected_removed:
            return None
    else:
        return None

    recapture_map = {item['live_body']: item['candidate_body'] for item in (recaptures or ())
                     if isinstance(item, dict) and item.get('live_body') and item.get('candidate_body') and item.get('receipt') in new_receipts}
    covered_events = {
        r['event_id'] for r in cand_list
        if r.get('video_key') and r.get('event_id') is not None and r.get('decision') == 'linked' and r.get('status') in ('asserted', 'decided')
    }
    official_events = {
        r['event_id'] for r in removed
        if r['event_id'] is not None and (
            r.get('basis') == 'publisher_link'
            or (r.get('note') or '').split(' [via ', 1)[0].split(':', 1)[0] == 'house_single_day_generic'
        )
    }
    official = _meeting_videos(candidate_dir, official_events)
    base_official = _meeting_videos(base_dir, {r['event_id'] for r in removed
                                               if r.get('basis') == 'publisher_link' and r['event_id'] is not None})
    publisher_links = {(r['event_id'], r['video_key']) for r in cand_list if r.get('video_key')
                       and r.get('basis') == 'publisher_link' and r.get('decision') == 'linked'
                       and r.get('status') == 'asserted' and r.get('source_ref') == 'meetings.videos'}
    corroborated = defaultdict(set)
    cand_page_by_event = defaultdict(set)
    cand_page_by_video_event = {}
    for r in cand_list:
        if (r.get('basis') == 'committee_page' and r.get('event_id') is not None
                and r.get('decision') == 'linked' and r.get('status') in ('asserted', 'decided')):
            sref = r.get('source_ref') or ''
            cites = set()
            if sref.startswith('committee_page:'):
                cites.add(sref.removeprefix('committee_page:'))
            note = r.get('note') or ''
            base_note = note.split(' [via ', 1)[0].split(':', 1)[0]
            if (r['video_key'] in official.get(r['event_id'], ()) and (r['event_id'], r['video_key']) in publisher_links
                    and sref.startswith('committee_page:') and base_note != 'house_single_day_generic'):
                corroborated[r['event_id']].add(r['video_key'])
            if '[via committee_page:' in note:
                cites.add(note.split('[via committee_page:', 1)[1].split(']', 1)[0])
            cand_page_by_event[r['event_id']].update((r['video_key'], body) for body in cites if r.get('video_key'))
            if r.get('video_key'):
                cand_page_by_video_event.setdefault((r['video_key'], r['event_id']), set()).update(cites)

    base_det_path, cand_det_path = Path(base_dir) / 'detail.parquet', Path(candidate_dir) / 'detail.parquet'
    new_html_bodies = set()
    if (base_det_path.is_file() and cand_det_path.is_file()
            and 'saved_body' in pq.read_schema(base_det_path).names
            and {'saved_body', 'saved_media_type'}.issubset(pq.read_schema(cand_det_path).names)):
        held_bodies = {b.hex() if isinstance(b, bytes) else str(b).lower()
                       for b in pq.read_table(base_det_path, columns=['saved_body'])['saved_body'].to_pylist() if b}
        for r in pq.read_table(cand_det_path, columns=['saved_body', 'saved_media_type']).to_pylist():
            b = r.get('saved_body')
            if b and r.get('saved_media_type') == PAGE_MEDIA:
                hx = b.hex() if isinstance(b, bytes) else str(b).lower()
                if hx not in held_bodies:
                    new_html_bodies.add(hx)

    proven = []
    for row in removed:
        ev, vk = row.get('event_id'), row.get('video_key')
        if ev is None or ev not in covered_events:
            return None
        if row.get('basis') == 'publisher_link':
            snap = (publisher_receipts or {}).get(ev)
            prov = (meeting_prov or {}).get(ev)
            if (row.get('source_ref') == 'meetings.videos'
                    and row.get('decision') == 'linked'
                    and row.get('status') == 'asserted'
                    and bool(vk)
                    and vk in base_official.get(ev, ())
                    and vk not in official.get(ev, ())
                    and _fresh_publisher_snapshot(snap, prov, require_house_xml_unchanged=True)
                    and vk not in snap['videos']):
                replacements = sorted(
                    video for video in (snap['videos'] & official.get(ev, set()))
                    if video != vk and (ev, video) in publisher_links and ev in cand_rec.get(video, ())
                )
                if replacements:
                    proven.append(dict(
                        match_id=row['match_id'], event_id=ev, video_key=vk,
                        reason='publisher_listing_updated',
                        replacement_video_keys=replacements,
                        publisher_receipt=dict(
                            receipt_key=snap['receipt_key'],
                            receipt_line=snap['receipt_line'],
                            body_sha256=snap['body_sha256'],
                            videos=sorted(snap['videos']),
                        ),
                        claims={},
                    ))
                    continue
            return None
        if row.get('basis') != 'committee_page':
            return None
        sref = row.get('source_ref') or ''
        live_page = sref.removeprefix('committee_page:') if sref.startswith('committee_page:') else None
        cand_page = recapture_map.get(live_page) if live_page else None
        recaptured = [(video, body) for video, body in cand_page_by_event[ev] if body == cand_page]
        if recaptured:
            proven.append(dict(match_id=row['match_id'], event_id=ev, video_key=vk, reason='recaptured_page',
                               live_page=live_page, candidate_page=cand_page, claims={ev: recaptured}))
            continue
        if ((row.get('note') or '').split(' [via ', 1)[0].split(':', 1)[0] == 'house_single_day_generic'
                and vk not in official.get(ev, ()) and row.get('decision') == 'linked'
                and row.get('status') == 'asserted' and live_page and base_rec.get(vk) == {ev} and cand_rec.get(vk) == set()):
            alternatives = sorted(video for video in corroborated.get(ev, ()) if video != vk and ev in cand_rec.get(video, ()))
            if len(alternatives) == 1:
                video = alternatives[0]
                proven.append(dict(match_id=row['match_id'], event_id=ev, video_key=vk, reason='publisher_corroborated',
                                   replacement_video_key=video, candidate_page=None, claims={ev: [(video, None)]}))
                continue
        if vk and vk in base_rec and vk in cand_rec:
            old_evs, new_evs = base_rec[vk], cand_rec[vk]
            added_evs = new_evs - old_evs
            if ev in old_evs and ev not in new_evs and new_evs and added_evs and all(
                bool(cand_page_by_video_event.get((vk, aev), set()) & new_html_bodies) for aev in added_evs
            ):
                proven.append(dict(match_id=row['match_id'], event_id=ev, video_key=vk, reason='event_ids_replaced',
                                   new_event_ids=sorted(added_evs), claims={event: [(vk, page) for page in
                                       cand_page_by_video_event[vk, event] & new_html_bodies] for event in added_evs}))
                continue
        return None
    return proven


def added_recording_pages(added, pages, new):
    """Attribute each unlinked addition to one admitted receipt record, then count per record."""
    additions = {}
    for video in sorted(added):
        sources = pages.get(video, {})
        for body, source in sorted(sources.items()):
            if source.get('receipt_key') in new:
                additions[video] = dict(page_body=body, **source)
                break
    missing = sorted(set(added) - additions.keys())
    if missing:
        return {}, [f'data-only night: {len(missing)} added recordings lack a linking page from a new receipt (first {missing[:3]})']
    counts = Counter(
        (source['receipt_key'], source['receipt_line'])
        if type(source.get('receipt_line')) is int else (source['receipt_key'], None)
        for source in additions.values()
    )
    return additions, [
        f'data-only night: {f"{key}:{line}" if line is not None else key} accounts for {n} added recordings, '
        f'above the limit of {UNLINKED_PER_RECEIPT}'
        for (key, line), n in sorted(counts.items(), key=lambda item: (item[0][0], item[0][1] is not None, item[0][1] or 0))
        if n > UNLINKED_PER_RECEIPT
    ]


def _linked_additions(base_dir, candidate_dir, linked, pages, *, publisher_receipts=None, meeting_prov=None,
                      cand_rows=None):
    """Each event must have a linked match and independent publisher or raw committee-page evidence."""
    import pyarrow.parquet as pq
    proven = defaultdict(dict)
    rows = None
    if cand_rows is not None:
        rows = [r for r in cand_rows if r.get('video_key') in linked]
    else:
        path = Path(candidate_dir) / 'recording_matches.parquet'
        columns = ['event_id', 'video_key', 'basis', 'source_ref', 'decision', 'status']
        if path.is_file() and set(columns) <= set(pq.read_schema(path).names):
            names = set(pq.read_schema(path).names)
            read_cols = [*columns, 'note'] if 'note' in names else columns
            rows = pq.read_table(path, columns=read_cols, filters=[('video_key', 'in', sorted(linked))]).to_pylist()
    if rows is not None:
        publisher_events = {
            r['event_id'] for r in rows
            if r['basis'] == 'publisher_link' and r['source_ref'] == 'meetings.videos'
            and r['decision'] == 'linked' and r['status'] == 'asserted'
        }
        listed = _meeting_videos(candidate_dir, publisher_events)
        held = _meeting_videos(base_dir, publisher_events)
        for row in rows:
            event, video = row['event_id'], row['video_key']
            if event not in linked[video] or row['decision'] != 'linked' or row['status'] not in ('asserted', 'decided'):
                continue
            if (row['basis'] == 'publisher_link' and row['source_ref'] == 'meetings.videos'
                    and row['status'] == 'asserted' and video in listed.get(event, ())):
                snap = (publisher_receipts or {}).get(event)
                prov = (meeting_prov or {}).get(event)
                if _fresh_publisher_snapshot(snap, prov) and video in snap['videos']:
                    proven[video][event] = dict(
                        corroboration='publisher_receipt',
                        receipt_key=snap['receipt_key'],
                        receipt_line=snap['receipt_line'],
                        body_sha256=snap['body_sha256'],
                    )
                    continue
            note = row.get('note') or ''
            for body, source in sorted(pages.get(video, {}).items()):
                page_names_event = event in source.get('event_ids', ())
                # A new listing and a new match can share the same faulty model output.
                # Confirm the event independently on the page or in the held publisher listing.
                publisher = (row['basis'] == 'publisher_link' and row['source_ref'] == 'meetings.videos'
                             and row['status'] == 'asserted'
                             and video in listed.get(event, ()) and (page_names_event or video in held.get(event, ())))
                committee = (row['basis'] == 'committee_page' and page_names_event
                             and (row['source_ref'] == 'committee_page:' + body or f'[via committee_page:{body}]' in note))
                if publisher or committee:
                    proven[video][event] = dict(page_body=body, corroboration='committee_page' if page_names_event else 'held_publisher',
                                               **source)
                    break
    missing = [(video, ev) for video in sorted(linked) for ev in sorted(linked[video] - proven[video].keys())]
    return proven, ([f'data-only night: {len(missing)} video/event pairs on added recordings lack publisher or '
                     f'committee-page corroboration (first {missing[:3]})'] if missing else [])


def _prove_recording_changes(base_dir, candidate_dir, *, removed, expected, expected_unlinked, recaptures, new, page_proof,
                             read_receipt=None, verified_publisher_removed=0, updated_events=None):
    """Select added keys from the tables and verify their pages and every replacement in one scan."""
    base, candidate = _recording_events(base_dir), _recording_events(candidate_dir)
    if base is None and candidate is None and not (removed or expected):
        return {}, []
    if base is None or candidate is None:
        return {}, ['data-only night: the recording tables cannot identify the added recordings']
    added = {video: candidate[video] for video in candidate.keys() - base.keys()}
    empty = [video for video, events in added.items() if not events]
    if len(added) != expected or len(empty) != expected_unlinked or any(not video for video in added):
        return {}, [f'data-only night: expected {expected} added recordings ({expected_unlinked} unlinked), '
                    f'found {len(added)} ({len(empty)} unlinked) in the recording tables']
    linked = {video: events for video, events in added.items() if events}
    base_rm_rows, cand_rm_list = _load_recording_matches(base_dir, candidate_dir) if removed else (None, None)
    cand_linked_rows = (
        [r for r in cand_rm_list if r.get('video_key') in linked]
        if (linked and cand_rm_list is not None)
        else (_load_candidate_linked_matches(candidate_dir, linked) if linked else None)
    )
    publisher_events = set()
    if cand_linked_rows is not None:
        for row in cand_linked_rows:
            vk, ev = row.get('video_key'), row.get('event_id')
            if (vk in linked and ev in linked[vk]
                    and row.get('basis') == 'publisher_link'
                    and row.get('source_ref') == 'meetings.videos'
                    and row.get('decision') == 'linked'
                    and row.get('status') == 'asserted'
                    and type(ev) is int):
                publisher_events.add(ev)
    if removed and base_rm_rows is not None and cand_rm_list is not None:
        cand_ids = {r['match_id'] for r in cand_rm_list if r.get('match_id')}
        removed_ids = base_rm_rows.keys() - cand_ids
        if len(removed_ids) <= REMOVED_RECORDING_MATCHES:
            non_pub_count = sum(base_rm_rows[mid].get('basis') != 'publisher_link' for mid in removed_ids)
            if non_pub_count != removed:
                for mid in removed_ids:
                    row = base_rm_rows[mid]
                    if row.get('basis') == 'publisher_link' and type(row.get('event_id')) is int:
                        publisher_events.add(row['event_id'])
    publisher_receipts = _publisher_meeting_receipts(publisher_events, new, read_receipt) if publisher_events else {}
    meeting_prov = _meeting_provenance(base_dir, candidate_dir, publisher_events) if publisher_receipts else {}
    replacements = (_recording_match_replacements(
        base_dir, candidate_dir, base, candidate, expected_removed=removed,
        recaptures=recaptures, new_receipts=new, publisher_receipts=publisher_receipts,
        meeting_prov=meeting_prov, verified_publisher_removed=verified_publisher_removed,
        updated_events=updated_events, base_rows=base_rm_rows, cand_list=cand_rm_list,
    ) if removed else [])
    # A replacement also claims a proceeding video, so its receipt must verify that scoped link.
    wanted = {video: events.copy() for video, events in added.items()}
    for row in replacements or ():
        for event, choices in row['claims'].items():
            for video, _ in choices:
                wanted.setdefault(video, set()).add(event)
    supplied = page_proof(wanted, new) if wanted and page_proof else {}
    pages = {video: {body: src for body, src in sources.items() if src.get('receipt_key') in new}
             for video, sources in supplied.items()}
    facts, reasons = {}, []
    for row in replacements or ():
        sources = []
        for event, choices in sorted(row.pop('claims').items()):
            proof = None
            for video, body in sorted(choices, key=lambda item: (item[0], item[1] or '')):
                candidates = [(body, pages.get(video, {}).get(body))] if body else sorted(pages.get(video, {}).items())
                for cand_body, source in candidates:
                    if not source:
                        continue
                    named = source.get('event_ids', ())
                    if event in named or (row['reason'] == 'recaptured_page' and not named):
                        proof = dict(event_id=event, video_key=video, page_body=cand_body, **source)
                        break
                if proof:
                    break
            if not proof:
                reasons.append(f'data-only night: removed keys match {row["match_id"]} lacks a corroborating new page receipt for event {event}')
                break
            if row.get('reason') == 'publisher_corroborated':
                row['candidate_page'] = proof['page_body']
            sources.append(proof)
        if row.get('reason') != 'publisher_listing_updated':
            row['page_receipts'] = sources
    if replacements and not reasons:
        facts['replaced_recording_matches'] = replacements
    if empty:
        facts['added_recording_pages'], missing = added_recording_pages(empty, pages, new)
        reasons.extend(missing)
    if linked:
        facts['added_recording_events'], missing = _linked_additions(
            base_dir, candidate_dir, linked, pages,
            publisher_receipts=publisher_receipts, meeting_prov=meeting_prov, cand_rows=cand_linked_rows,
        )
        reasons.extend(missing)
    return facts, reasons


def data_only_causes(report, *, candidate_record, live_records, candidate_receipt_keys, base_dir, candidate_dir, link_proof=None,
                     qualification_files=None, unreadable_files=None, recording_page_proof=None,
                     read_receipt=None, new_receipt_records=None):
    """Cause entries for every failing group of a night only new receipts can explain.

    `live_records` are the live release's kept input records (`receipt_pins.kept_input_records`).
    Returns (entries, reasons, facts); entries is empty unless every check passes, and every
    refusal found is returned, so a stopped night names all of it. `link_proof(rule, new_receipts)` may prove
    link findings (`recaptured_pages`); facts then carries `proven_corrections` for the link rule.
    """
    from congress_api.lake.versions import version_digest
    from viewer_publication.release_gate import group_id
    # The same receipt set the traced proof calls live: every key any kept input of the release read.
    held = {key for entry in live_records for key in entry['receipt_keys']}
    if not held:
        return [], ['data-only night: the live release has no receipt set to compare with'], {}
    same = [entry for entry in live_records
            if all(candidate_record.get(name) is not None and _same_input(name, candidate_record[name], entry['record'].get(name))
                   for name in SAME_INPUTS)]
    candidate = set(candidate_receipt_keys)
    new, groups = candidate - held, report['failing']
    reasons = [] if same else _input_reasons(candidate_record, live_records)
    added_u_keys = []
    if same:
        from congress_api.retention.qualification_facts import load_qualification_facts
        from viewer_publication.archive_model_job import provenance_record_kind
        live_q_keys = {item['key'] for item in (same[-1]['record'].get('provenance') or ())
                       if isinstance(item, dict) and provenance_record_kind(item.get('key')) == 'qualifications'}
        cand_q_keys = {item['key'] for item in (candidate_record.get('provenance') or ())
                       if isinstance(item, dict) and provenance_record_kind(item.get('key')) == 'qualifications'}
        added_q_keys = cand_q_keys - live_q_keys
        if added_q_keys:
            by_key = {item['key']: item for item in (qualification_files or ()) if isinstance(item, dict) and isinstance(item.get('key'), str)}
            missing_q = sorted(added_q_keys - set(by_key))
            if missing_q:
                reasons.append(f'data-only night: added qualification provenance lacks verified files ({missing_q[:3]})')
            else:
                loaded_q = load_qualification_facts([by_key[k] for k in sorted(added_q_keys)])
                if loaded_q.get('stale', 0) > 0 or loaded_q.get('unbound_facts', 0) > 0:
                    reasons.append('data-only night: added qualification provenance contains stale or receipt-unbound records')
                outside_q = sorted((loaded_q.get('all_receipt_keys') or set()) - candidate)
                if outside_q:
                    reasons.append(f'data-only night: added qualification provenance cites unknown receipts ({outside_q[:3]})')
        live_u_keys = {item['key'] for item in (same[-1]['record'].get('provenance') or ())
                       if isinstance(item, dict) and provenance_record_kind(item.get('key')) == 'unreadable'}
        cand_u_etags = {item['key']: item['etag'] for item in (candidate_record.get('provenance') or ())
                        if isinstance(item, dict) and provenance_record_kind(item.get('key')) == 'unreadable'}
        added_u_keys = sorted(set(cand_u_etags) - live_u_keys)
        if added_u_keys:
            reasons.extend(_unreadable_reasons(added_u_keys, cand_u_etags, unreadable_files))
    if held - candidate:
        reasons.append(f'data-only night: {len(held - candidate)} receipts the live release read are absent from the '
                       f'candidate (first {sorted(held - candidate)[:3]})')
    if not new:
        reasons.append('data-only night: the candidate read no receipt the live release did not, so nothing explains a difference')
    counts = {group_id(dict(g, file=file)): g['count'] for file in ('recording_matches.parquet', 'recordings.parquet')
              for g in report['files'].get(file, {}).get('groups', ())
              if g['status'] == 'unverified' and not g.get('flag') and not g.get('refetch_only')}
    removed = -counts.get(RECORDING_MATCH_REMOVAL_ID, 0)
    from viewer_publication.release_comparison import MEETING_UPDATE
    verified_pub_removed = -sum(
        g['count'] for g in report['files'].get('recording_matches.parquet', {}).get('groups', ())
        if g.get('group') == 'removed keys' and g.get('status') == 'verified'
        and g.get('refetch_only') and g.get('cause') == MEETING_UPDATE and g.get('count', 0) < 0
    )
    tentative = set()
    if 0 < removed <= REMOVED_RECORDING_MATCHES:
        tentative.add(RECORDING_MATCH_REMOVAL_ID)
    additions = [g for g in report['files'].get('recordings.parquet', {}).get('groups', ()) if g['group'] == 'added keys']
    empty_groups = {group_id(dict(g, file='recordings.parquet')) for g in additions if g['cause'].startswith('empty event_ids;')}
    tentative.update(empty_groups)
    receipt_records = len(new)
    if new_receipt_records is not None:
        if type(new_receipt_records) is not int or new_receipt_records < 0:
            raise ValueError(f'new_receipt_records must be a non-negative integer: {new_receipt_records!r}')
        receipt_records = new_receipt_records
    elif new and read_receipt is not None:
        receipt_records, count_reasons = count_new_receipt_records(new, read_receipt)
        reasons.extend(count_reasons)
    receipt_unit = 'new receipt records' if receipt_records != len(new) else 'new receipts'
    group_reasons = _group_reasons(report, receipt_records, proven_groups=tentative, receipt_unit=receipt_unit)
    lost, columns = _column_reasons(base_dir, candidate_dir)
    stopped, proven, link_facts = _link_reasons(report['link_rule'], link_proof if not (reasons or group_reasons or lost) else None, new)
    recording_facts = {}
    updated_events = report['files'].get('meetings.parquet', {}).get('congress_gov_updates')
    if not (stopped or reasons or group_reasons or lost):
        recording_facts, reasons = _prove_recording_changes(base_dir, candidate_dir, removed=removed, expected=sum(g['count'] for g in additions),
            expected_unlinked=sum(g['count'] for g in additions if g['cause'].startswith('empty event_ids;')),
            recaptures=link_facts.get('recaptures', ()), new=new, page_proof=recording_page_proof,
            read_receipt=read_receipt, verified_publisher_removed=verified_pub_removed,
            updated_events=updated_events)
    proven_groups = set()
    if 'replaced_recording_matches' in recording_facts:
        proven_groups.add(RECORDING_MATCH_REMOVAL_ID)
    if 'added_recording_pages' in recording_facts:
        proven_groups.update(empty_groups)
    if proven_groups != tentative:
        group_reasons = _group_reasons(report, receipt_records, proven_groups=proven_groups, receipt_unit=receipt_unit)
    reasons = [*stopped, *reasons, *group_reasons, *lost]
    if reasons:
        return [], reasons, {}
    facts = dict(version=1, profile_sha256=version_digest(packages={}, files={}, values=candidate_record['profile']),
                 live_input=same[-1]['key'], live_receipts=len(held), new_receipts=len(new),
                 new_receipt_records=receipt_records, new_receipt_keys=sorted(new),
                 groups=len(groups), columns_compared=columns, proven_corrections=proven, **link_facts, **recording_facts,
                 **(dict(added_unreadable_files=added_u_keys) if added_u_keys else {}),
                 caps=dict(unlinked_recordings_per_receipt=UNLINKED_PER_RECEIPT, recaptured_pages=RECAPTURED_PAGES, removed_recording_matches=REMOVED_RECORDING_MATCHES,
                           unreadable_records=UNREADABLE_RECORDS,
                           group_share=GROUP_SHARE, group_floor=GROUP_FLOOR,
                           group_rows_per_receipt=GROUP_ROWS_PER_RECEIPT, file_rows_per_receipt=FILE_ROWS_PER_RECEIPT,
                           removal_share=REMOVAL_SHARE, removed_documents=REMOVED_DOCUMENTS,
                           column_loss_share=COLUMN_LOSS_SHARE, column_loss_floor=COLUMN_LOSS_FLOOR))
    has_pub_replacement = any(
        r.get('reason') == 'publisher_listing_updated' for r in recording_facts.get('replaced_recording_matches', ())
    )
    recording_causes = {UNLINKED_RECORDINGS_ID: 'A page stored in a new receipt links to each added recording.',
                        RECORDING_MATCH_REMOVAL_ID: ('Each removed recording match has a verified replacement.'
                                                     if has_pub_replacement
                                                     else 'Each removed committee-page match has a verified replacement.')}
    return [dict(id=group_id(group), count=group['count'], disposition='explained', automatic=True,
                 cause=recording_causes.get(group_id(group), DATA_ONLY_CAUSE),
                 tickets=['ct-618r', 'ct-pz32'] if group_id(group) == RECORDING_MATCH_REMOVAL_ID else ['ct-pz32'])
            for group in groups], [], facts


def unattended_causes(report, *, traced, data_only):
    """Decide a night that has no cause record: (entries, reasons, data-only facts or None).

    The traced proof decides every night it can read, pass or refuse. Only a night with a
    difference outside its scope goes to the data-only rule.
    """
    from viewer_publication.release_gate import untraceable_groups
    outside = untraceable_groups(report)
    if not outside:
        return (*traced(report), None)
    entries, reasons, facts = data_only(report)
    if reasons:
        # What a person reads first is why this night is not a data-only night; the traced proof
        # ran no check, so one line says so in place of one per group.
        return [], [*reasons, f'automatic causes: {len(outside)} differences are not additions the traced proof reads, '
                              'so it ran no check'], None
    return entries, [], facts

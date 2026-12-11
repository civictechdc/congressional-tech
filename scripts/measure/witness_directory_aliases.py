"""Verify old person URLs against complete witness membership in two sealed viewer releases."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq


def read_tables(release, columns):
    manifest = json.loads((release / 'manifest.json').read_text())
    rows = {}
    for table, selected in columns.items():
        path = release / f'{table}.parquet'
        seal = next(f for f in manifest['files'] if f['name'] == path.name)
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != seal['sha256']:
                raise ValueError(f'{path} disagrees with release manifest')
        rows[table] = pq.read_table(path, columns=selected).to_pylist()
    return manifest['release_id'], rows


def destinations(row, target, candidates):
    if row['status'] == 'unambiguous':
        return {row[target]}
    if row['status'] == 'ambiguous':
        return set(row[candidates])
    return {None}


def qualification(possible):
    if None in possible:
        return 'unresolved', None, []
    targets = sorted(possible)
    if len(targets) > 1:
        return 'ambiguous', None, targets
    if len(targets) == 1:
        return 'unambiguous', targets[0], []
    return 'unresolved', None, []


def verify(previous, candidate):
    alias_fields = ['old_person_key', 'person_key', 'status', 'kind', 'candidate_keys']
    base_id, old = read_tables(previous, {
        'people': ['person_key', 'witness_keys'], 'person_aliases': alias_fields,
    })
    release_id, cur = read_tables(candidate, {
        'people': ['person_key'], 'witnesses': ['witness_key', 'person_key'],
        'witness_key_map': ['old_key', 'witness_key', 'status', 'candidate_keys'],
        'person_aliases': alias_fields,
    })
    live = {p['person_key'] for p in cur['people']}
    owner = {w['witness_key']: w['person_key'] for w in cur['witnesses']}
    successor = {m['old_key']: destinations(m, 'witness_key', 'candidate_keys') for m in cur['witness_key_map']}
    retired = {}
    for profile in old['people']:
        key = profile['person_key']
        if key in live:
            continue
        possible = set()
        for witness in profile['witness_keys'] or ():
            if witness in owner:
                possible.add(owner[witness])
            else:
                possible.update(owner.get(new) for new in successor.get(witness, {None}))
        retired[key] = possible

    expected = {key: qualification(opts) for key, opts in retired.items()}
    for previous_alias in old['person_aliases']:
        old_key = previous_alias['old_person_key']
        if old_key in live or old_key in expected:
            continue
        possible = set()
        for key in destinations(previous_alias, 'person_key', 'candidate_keys'):
            if key in live:
                possible.add(key)
            else:
                possible.update(retired.get(key, {None}))
        expected[old_key] = qualification(possible)

    actual = {row['old_person_key']: row for row in cur['person_aliases']}
    if len(actual) != len(cur['person_aliases']) or actual.keys() != expected.keys():
        raise ValueError(f'Alias key-set mismatch: {sorted(actual.keys() ^ expected.keys())[:12]}')
    for key, wanted in expected.items():
        row = actual[key]
        observed = row['status'], row['person_key'], row['candidate_keys']
        if observed != wanted or ((row['kind'] is None) != (row['status'] == 'unresolved')):
            raise ValueError(f'Wrong alias for {key}: expected {wanted}, got {row}')
    return {
        'base': base_id, 'release': release_id, 'verified_aliases': len(actual),
        'dispositions': dict(Counter(row['status'] for row in actual.values())),
        'newly_retired': {key: dict(status=expected[key][0], target=expected[key][1], candidates=expected[key][2])
                          for key in sorted(retired)},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.baseline, args.candidate)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print({k: v for k, v in result.items() if k != 'newly_retired'}, 'newly retired', len(result['newly_retired']))

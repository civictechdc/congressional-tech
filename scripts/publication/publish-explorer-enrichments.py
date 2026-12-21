"""Add verified JSON objects to an immutable Explorer catalog and publish its new selector last."""
import argparse
import base64
import gzip
import hashlib
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

SHA = re.compile(r'[0-9a-f]{64}')
PUBLIC = 'https://congressional-data.spicygov.ai/viewer-publications/'
AGENT = 'congressional-tech-explorer-publication/1.0 (+https://github.com/civictechdc/congressional-tech)'


def public_bytes(url):
    req = urllib.request.Request(url, headers={'User-Agent': AGENT, 'Accept-Encoding': 'gzip'})
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read()
        return gzip.decompress(body) if response.headers.get('Content-Encoding') == 'gzip' else body


def check_archive(release, live, *, staged_after=None, staged=None):
    """Prepare against either the selected generation or its exact staged successor."""
    if not isinstance(release, str) or not SHA.fullmatch(release):
        raise ValueError('Invalid archive ID')
    if staged_after is None:
        if live.get('release_id') != release:
            raise ValueError('The production archive differs from the build')
    elif (not SHA.fullmatch(staged_after) or release == staged_after
          or live.get('release_id') != staged_after or not staged
          or staged.get('previous_release_id') != staged_after
          or staged.get('release_id') != release):
        raise ValueError('The staged archive and its predecessor differ from the build')


def run(data, endpoint, bucket, workers, *, staged_after=None, write_staged_pointer=False,
        browse_index_sha256=None, browse_bundle_sha256=None, browse_bundle_size=None):
    receipt = json.loads((data / 'receipt.json').read_bytes())
    selector = (data / 'selector.json').read_bytes()
    selection = json.loads(selector)
    base, root = receipt['baseRoot'], selection['root']['sha256']
    if not SHA.fullmatch(base) or not SHA.fullmatch(root) or root != receipt['root']:
        raise ValueError('Unexpected catalog identity')
    if selection.get('scope') != 'archive' or selection['root']['path'] != f'objects/{root}.json' or selection['release_id'] != receipt['release']:
        raise ValueError('Unexpected record selector')
    prefix = f'viewer-publications/catalogs/{base}/'
    public_pool = PUBLIC + f'catalogs/{base}/'
    if staged_after is not None:
        from viewer_publication.archive_publish import read_staged_pointer
        reader = boto3.client('s3', endpoint_url=endpoint, region_name='auto',
                              config=Config(retries={'total_max_attempts': 1}))

    def check_selection():
        live = json.loads(public_bytes(PUBLIC + 'manifest.json'))
        staged = read_staged_pointer(reader, bucket=bucket) if staged_after is not None else None
        check_archive(selection['release_id'], live, staged_after=staged_after, staged=staged)
        previous = json.loads(public_bytes(public_pool + 'selector.json'))
        if previous['release_id'] != selection['release_id'] or previous['root']['sha256'] != base:
            raise ValueError('The production archive or base catalog differs from the build')
    check_selection()
    objects = data / 'objects'
    paths = list(objects.iterdir())
    if len(paths) != receipt['stagedObjects'] or (objects / (root + '.json')).stat().st_size != selection['root']['size']:
        raise ValueError('Incomplete staged object inventory')
    config = Config(max_pool_connections=workers, retries={'mode':'standard','max_attempts':8},
                    request_checksum_calculation='when_required')
    client = boto3.client('s3', endpoint_url=endpoint, region_name='auto', config=config)

    def inventory():
        return {o['Key']: (o['Size'], o['ETag'].strip('"'))
                for page in client.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=prefix)
                for o in page.get('Contents', [])}

    existing = inventory()
    def put(key, raw, sha):
        encoded = gzip.compress(raw, compresslevel=4, mtime=0)
        md5 = hashlib.md5(encoded, usedforsecurity=False)
        identity = (len(encoded), md5.hexdigest())
        if key in existing:
            if existing[key] != identity:
                raise ValueError(f'Existing object differs: {key}')
        else:
            try:
                result = client.put_object(Bucket=bucket, Key=key, Body=encoded, IfNoneMatch='*',
                    ContentMD5=base64.b64encode(md5.digest()).decode(), ContentType='application/json',
                    ContentEncoding='gzip', CacheControl='public,max-age=31536000,immutable',
                    Metadata={'sha256':sha, 'decoded-bytes':str(len(raw))})
                if result['ETag'].strip('"') != identity[1]:
                    raise ValueError(f'Upload checksum mismatch: {key}')
            except ClientError as error:
                if error.response['ResponseMetadata']['HTTPStatusCode'] not in {409,412}:
                    raise
                head = client.head_object(Bucket=bucket, Key=key)
                if (head['ContentLength'], head['ETag'].strip('"')) != identity:
                    raise ValueError(f'Concurrent upload differs: {key}') from error
        return key, identity

    def upload(path):
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if path.name != sha + '.json':
            raise ValueError(f'Object failed verification: {path}')
        return put(prefix + 'objects/' + path.name, raw, sha)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        expected = {}
        for key, identity in pool.map(upload, paths):
            expected[key] = identity
            if len(expected) % 10000 == 0:
                print(f'Verified {len(expected)} of {len(paths)} prepared objects', flush=True)
    remote = inventory()
    if any(remote.get(k) != identity for k, identity in expected.items()):
        raise ValueError('Uploaded object inventory mismatch')
    if hashlib.sha256(public_bytes(public_pool + selection['root']['path'])).hexdigest() != root:
        raise ValueError('Public root failed verification')
    check_selection()
    name = f'selector-{root}.json'
    put(prefix + name, selector, hashlib.sha256(selector).hexdigest())
    if public_bytes(public_pool + name) != selector:
        raise ValueError('Public selector failed verification')
    new = {k:v for k,v in expected.items() if k not in existing}
    result = {'selector':public_pool + name, 'root':root, 'verifiedObjects':len(expected),
              'addedObjects':len(new), 'addedGzipBytes':sum(v[0] for v in new.values())}
    if write_staged_pointer:
        from datetime import datetime, timezone
        from viewer_publication.archive_publish import (
            EXPLORER_STAGED_POINTER,
            explorer_bundle_key,
            validate_explorer_pointer,
            verify_explorer_bundle,
        )
        pointer_payload = validate_explorer_pointer({
            'version': 1,
            'release_id': selection['release_id'],
            'index_sha256': browse_index_sha256,
            'bundle_sha256': browse_bundle_sha256,
            'bundle_size': browse_bundle_size,
            'record_pool': base,
            'record_root': root,
            'selector_sha256': hashlib.sha256(selector).hexdigest(),
            'staged_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        })
        bundle_key = explorer_bundle_key(pointer_payload['release_id'], pointer_payload['index_sha256'])
        verify_explorer_bundle(
            client,
            bucket=bucket,
            bundle_key=bundle_key,
            expected_size=pointer_payload['bundle_size'],
            expected_sha256=pointer_payload['bundle_sha256'],
        )
        encoded_pointer = json.dumps(pointer_payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
        client.put_object(Bucket=bucket, Key=EXPLORER_STAGED_POINTER, Body=encoded_pointer,
                          ContentLength=len(encoded_pointer), ContentType='application/json',
                          CacheControl='no-store')
        result['stagedPointer'] = EXPLORER_STAGED_POINTER
        result['explorerPointer'] = pointer_payload
    return result


def seed_live_pointer(endpoint, bucket, workers, *, release_id, index_sha256, bundle_sha256,
                      bundle_size, record_pool, record_root, selector_sha256, overwrite=False, client=None):
    from viewer_publication.archive_publish import seed_explorer_live_pointer
    if client is None:
        config = Config(max_pool_connections=workers, retries={'mode': 'standard', 'max_attempts': 8},
                        request_checksum_calculation='when_required')
        client = boto3.client('s3', endpoint_url=endpoint, region_name='auto', config=config)
    pointer = {
        'version': 1,
        'release_id': release_id,
        'index_sha256': index_sha256,
        'bundle_sha256': bundle_sha256,
        'bundle_size': bundle_size,
        'record_pool': record_pool,
        'record_root': record_root,
        'selector_sha256': selector_sha256,
    }
    return seed_explorer_live_pointer(client, bucket=bucket, pointer=pointer, overwrite=overwrite)


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--data', type=Path)
    args.add_argument('--endpoint', required=True)
    args.add_argument('--bucket', default='congressional-tech-raw')
    args.add_argument('--workers', type=int, default=48, choices=range(1, 129), metavar='1..128')
    args.add_argument('--staged-after', help='Prepare an immutable selector for the staged successor of this live ID')
    args.add_argument('--write-staged-pointer', action='store_true',
                      help='Verify the browse tarball and write viewer-publications/explorer-staged.json')
    args.add_argument('--seed-live-pointer', action='store_true',
                      help='Verify existing R2 bundle and selector and write viewer-publications/explorer-live.json')
    args.add_argument('--release-id', help='64-hex release ID for --seed-live-pointer')
    args.add_argument('--record-pool', help='64-hex record pool root for --seed-live-pointer')
    args.add_argument('--record-root', help='64-hex record root for --seed-live-pointer')
    args.add_argument('--selector-sha256', help='64-hex uncompressed selector SHA-256 for --seed-live-pointer')
    args.add_argument('--overwrite', action='store_true',
                      help='Allow --seed-live-pointer to replace an existing explorer-live.json')
    args.add_argument('--browse-index-sha256', help='64-hex SHA-256 of explorer-browse/index.json')
    args.add_argument('--browse-bundle-sha256', help='64-hex SHA-256 of the explorer-browse .tar.gz bundle')
    args.add_argument('--browse-bundle-size', type=int, help='Exact byte size of the explorer-browse .tar.gz bundle')
    options = args.parse_args()
    if options.seed_live_pointer:
        missing = [
            flag for flag, val in (
                ('--release-id', options.release_id),
                ('--browse-index-sha256', options.browse_index_sha256),
                ('--browse-bundle-sha256', options.browse_bundle_sha256),
                ('--browse-bundle-size', options.browse_bundle_size),
                ('--record-pool', options.record_pool),
                ('--record-root', options.record_root),
                ('--selector-sha256', options.selector_sha256),
            )
            if val is None
        ]
        if missing:
            args.error(f"--seed-live-pointer requires: {', '.join(missing)}")
        print(json.dumps(seed_live_pointer(
            options.endpoint, options.bucket, options.workers,
            release_id=options.release_id,
            index_sha256=options.browse_index_sha256,
            bundle_sha256=options.browse_bundle_sha256,
            bundle_size=options.browse_bundle_size,
            record_pool=options.record_pool,
            record_root=options.record_root,
            selector_sha256=options.selector_sha256,
            overwrite=options.overwrite,
        )))
    else:
        if options.data is None:
            args.error('--data is required unless --seed-live-pointer is set')
        print(json.dumps(run(options.data, options.endpoint, options.bucket, options.workers,
                             staged_after=options.staged_after,
                             write_staged_pointer=options.write_staged_pointer,
                             browse_index_sha256=options.browse_index_sha256,
                             browse_bundle_sha256=options.browse_bundle_sha256,
                             browse_bundle_size=options.browse_bundle_size)))

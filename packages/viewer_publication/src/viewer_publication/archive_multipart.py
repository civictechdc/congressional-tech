"""Bounded create-only release uploads through the existing publication SDK.

The manifest keeps whole-file SHA-256/MD5. A separate, custody-bound transport
plan records R2's multipart ETag. No SDK mutation is automatically retried.
"""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import md5, sha256
import os
from pathlib import Path
import re
import threading

from congress_shared.custody import custody_identity

THRESHOLD = 64 << 20
PART_BYTES = 32 << 20
MIN_PART_BYTES = 5 << 20
MAX_PART_BYTES = 5 << 30
MAX_PARTS = 10_000
DEFAULT_WORKERS = 6

_SINGLE_ETAG = re.compile('[a-f0-9]{32}')
_MULTIPART_ETAG = re.compile(r'([a-f0-9]{32})-([1-9][0-9]*)')


def _identity(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
            stat.st_ctime_ns, stat.st_nlink)


def _require_source(source, stream, custody):
    if custody_identity(source) != custody or _identity(os.fstat(stream.fileno())) != custody:
        raise ValueError('Local publication asset changed during multipart transfer')


def _etag(parts):
    return md5(b''.join(bytes.fromhex(value) for value in parts)).hexdigest() + '-' + str(len(parts))


def _observed_etag(value):
    if isinstance(value, str) and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def is_valid_single_etag(value):
    observed = _observed_etag(value)
    return isinstance(observed, str) and _SINGLE_ETAG.fullmatch(observed) is not None


def is_valid_multipart_etag(value):
    observed = _observed_etag(value)
    if not isinstance(observed, str):
        return False
    match = _MULTIPART_ETAG.fullmatch(observed)
    return match is not None and 1 <= int(match.group(2)) <= MAX_PARTS


def require_inventory(size, *, part_bytes=None):
    pb = PART_BYTES if part_bytes is None else part_bytes
    if (type(pb) is not int or pb <= 0 or pb > MAX_PART_BYTES
            or type(size) is not int or size <= 0
            or not 1 <= (size + pb - 1) // pb <= MAX_PARTS):
        raise ValueError('Publication asset exceeds bounded multipart inventory')
    return (size + pb - 1) // pb


def require_plan(plan, size):
    if not isinstance(plan, dict) or set(plan) != {'kind', 'part_bytes', 'part_md5', 'etag'}:
        raise ValueError('Invalid publication multipart transport identity')
    pb = plan['part_bytes']
    min_pb = min(MIN_PART_BYTES, PART_BYTES)
    if (plan['kind'] != 'multipart' or type(pb) is not int or pb <= 0 or pb > MAX_PART_BYTES
            or (size > pb and pb < min_pb) or type(size) is not int or size <= 0):
        raise ValueError('Invalid publication multipart transport identity')
    count = (size + pb - 1) // pb
    if (not 1 <= count <= MAX_PARTS or not isinstance(plan['part_md5'], list)
            or len(plan['part_md5']) != count
            or any(not isinstance(value, str) or _SINGLE_ETAG.fullmatch(value) is None
                   for value in plan['part_md5']) or plan['etag'] != _etag(plan['part_md5'])):
        raise ValueError('Invalid publication multipart transport identity')
    return plan


def _status(error):
    return getattr(error, 'response', {}).get('ResponseMetadata', {}).get('HTTPStatusCode')


def _is_not_found(error):
    if _status(error) == 404:
        return True
    code = ((getattr(error, 'response', None) or {}).get('Error') or {}).get('Code')
    return str(code) in {'404', 'NoSuchKey', 'NotFound'}


def head_existing(client, *, bucket, key, size, expected_md5=None, expected_etag=None):
    """HEAD a content-addressed key before uploading.

    Returns ``(False, None)`` on 404. On 200, accepts exact ``ContentLength`` plus:
    - exact ``expected_etag`` match (or strong single-part ``expected_md5`` match) when
      ``expected_etag`` is known, or
    - strong single-part MD5 match (or valid pre-existing multipart ETag) on pre-upload
      checks so existing valid R2 objects (including older part sizes) are never re-uploaded.
    Raises ``ValueError`` if the existing remote object disagrees in size or ETag.
    """
    try:
        metadata = client.head_object(Bucket=bucket, Key=key)
    except Exception as error:
        if _is_not_found(error):
            return False, None
        raise
    observed = _observed_etag(metadata.get('ETag'))
    if metadata.get('ContentLength') != size:
        raise ValueError('Remote publication asset identity changed: ' + key)
    if expected_etag is not None:
        matches = (observed == expected_etag or (
            expected_md5 is not None and is_valid_single_etag(observed) and observed == expected_md5))
    elif is_valid_single_etag(observed):
        matches = expected_md5 is None or observed == expected_md5
    else:
        matches = is_valid_multipart_etag(observed)
    if not matches:
        raise ValueError('Remote publication asset identity changed: ' + key)
    return True, observed


def abort_attempt(client, bucket, key, attempt):
    """Abort only an exact retained upload ID, never a published object."""
    if attempt is None or attempt['stage'] in ('aborted', 'completed', 'closed'):
        return
    try:
        client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=attempt['id'])
    except Exception as error:
        if not _is_not_found(error):
            raise


def transfer(client, *, bucket, key, source, facts, content_type, cache_control, record,
             plan=None, custody=None, part_bytes=None, max_workers=DEFAULT_WORKERS, on_transport=None):
    """Single-pass bounded concurrent multipart upload with exact per-part & composite ETag checks.

    Streams ``part_bytes`` chunks concurrently (bounded by a semaphore acquired before each read
    and released on EOF, worker completion, error, or cancellation), computing whole-file SHA-256,
    MD5, and per-part MD5s in flight. ``record`` atomically journals the owned upload ID and stage;
    ``on_transport`` receives the verified multipart transport plan right before ``completing``.
    An uncertain completion remains journaled for HEAD reconciliation on the next invocation.
    """
    if plan is not None:
        require_plan(plan, facts['size'])
        pb = plan['part_bytes']
    else:
        pb = PART_BYTES if part_bytes is None else part_bytes
        require_inventory(facts['size'], part_bytes=pb)
    workers = int(max_workers)
    if type(max_workers) is bool or not 1 <= workers <= 32:
        raise ValueError('Multipart max_workers must be an integer between 1 and 32')
    source = Path(source)
    custody = custody_identity(source) if custody is None else custody
    if custody[2] != facts['size']:
        raise ValueError('Local publication asset size changed')
    arguments = dict(Bucket=bucket, Key=key)
    attempt = None
    completing = False
    with source.open('rb') as stream:
        _require_source(source, stream, custody)
        response = client.create_multipart_upload(**arguments, ContentType=content_type, CacheControl=cache_control)
        upload_id = response.get('UploadId')
        if not isinstance(upload_id, str) or not upload_id or len(upload_id) > 4096:
            raise ValueError('Publication SDK returned no multipart upload identity')
        attempt = dict(id=upload_id, stage='uploading')
        try:
            record(attempt)
            digest, checksum, size = sha256(), md5(), 0
            part_md5s = []
            completed_parts = {}
            slots = threading.BoundedSemaphore(workers)
            abort_event = threading.Event()

            def _upload_part(part_number, data, expected_part_md5):
                try:
                    if abort_event.is_set():
                        return None
                    result = client.upload_part(
                        **arguments,
                        UploadId=upload_id,
                        PartNumber=part_number,
                        Body=data,
                        ContentLength=len(data),
                        ContentMD5=b64encode(bytes.fromhex(expected_part_md5)).decode(),
                    )
                    etag = result.get('ETag')
                    if _observed_etag(etag) != expected_part_md5:
                        raise ValueError('Publication multipart part ETag differs from consumed bytes')
                    return part_number, etag
                except BaseException:
                    abort_event.set()
                    raise
                finally:
                    del data
                    slots.release()

            futures = set()
            part_number = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                try:
                    while True:
                        done = {f for f in futures if f.done()}
                        for fut in done:
                            futures.remove(fut)
                            uploaded = fut.result()
                            if uploaded is not None:
                                completed_parts[uploaded[0]] = uploaded[1]

                        slots.acquire()
                        submitted = False
                        try:
                            if abort_event.is_set():
                                break
                            block = stream.read(pb)
                            if not block:
                                break
                            part_number += 1
                            size += len(block)
                            if size > facts['size'] or part_number > MAX_PARTS:
                                raise ValueError('Local publication asset exceeds declared size')
                            part_hash = md5(block).hexdigest()
                            if plan is not None and (
                                part_number > len(plan['part_md5'])
                                or part_hash != plan['part_md5'][part_number - 1]
                            ):
                                raise ValueError('Local publication multipart part changed')
                            digest.update(block)
                            checksum.update(block)
                            part_md5s.append(part_hash)
                            fut = pool.submit(_upload_part, part_number, block, part_hash)
                            submitted = True
                            futures.add(fut)
                            del block
                        finally:
                            if not submitted:
                                slots.release()

                    for fut in as_completed(futures):
                        uploaded = fut.result()
                        if uploaded is not None:
                            completed_parts[uploaded[0]] = uploaded[1]
                except BaseException:
                    abort_event.set()
                    for fut in futures:
                        if fut.cancel():
                            slots.release()
                    for fut in futures:
                        if not fut.cancelled():
                            try:
                                fut.result()
                            except BaseException:
                                pass
                    raise

            if (stream.read(1) or size != facts['size']
                    or digest.hexdigest() != facts['sha256']
                    or ('md5' in facts and checksum.hexdigest() != facts['md5'])
                    or len(completed_parts) != len(part_md5s)):
                raise ValueError('Local publication multipart bytes differ from expected identity')
            _require_source(source, stream, custody)
            computed_plan = require_plan(
                dict(kind='multipart', part_bytes=pb, part_md5=part_md5s, etag=_etag(part_md5s)),
                size,
            )
            if on_transport is not None:
                on_transport(computed_plan)
            parts = [dict(PartNumber=number, ETag=completed_parts[number]) for number in range(1, len(part_md5s) + 1)]
            record(dict(id=upload_id, stage='completing'))
            completing = True
            try:
                result = client.complete_multipart_upload(
                    **arguments,
                    UploadId=upload_id,
                    MultipartUpload={'Parts': parts},
                    IfNoneMatch='*',
                )
            except Exception as error:
                if _status(error) == 412:
                    abort_attempt(client, bucket, key, attempt)
                    record(dict(id=upload_id, stage='aborted'))
                    return 'already_exists'  # Caller must still verify the exact remote identity.
                raise
            etag = result.get('ETag')
            if _observed_etag(etag) != computed_plan['etag']:
                raise ValueError('Publication multipart completion ETag differs from expected identity')
            record(dict(id=upload_id, stage='completed'))
            return 'created'
        except BaseException as error:
            if not completing:
                try:
                    abort_attempt(client, bucket, key, attempt)
                    record(dict(id=upload_id, stage='aborted'))
                except BaseException:
                    error.add_note('Owned multipart cleanup is unconfirmed; retained upload ID: ' + upload_id)
            raise

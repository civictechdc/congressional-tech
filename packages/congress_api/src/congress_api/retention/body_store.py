"""One create-only raw boundary. Adapters provide HEAD and atomic single-object create."""
from dataclasses import dataclass, replace
import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlsplit

from congress_shared.custody import VerifiedFile
from congress_shared.storage import single_put_md5

from congress_api.retention.receipt_privacy import credential_parameters

RAW_PREFIXES = ('bodies/', 'receipts/', 'provenance/')
BODY = re.compile(r'bodies/sha256/([a-f0-9]{2})/([a-f0-9]{64})(\.gz|\.pdf)?')
LEGACY_MULTIPART_ETAG = re.compile(r'("?)[0-9a-fA-F]{32}-[1-9][0-9]{0,4}\1')
# Seconds to wait before each HEAD look after an unacknowledged create (22s max per object).
SETTLE_SECONDS = (0, 2, 5, 15)
# Maximum cumulative reconciliation sleep seconds per writer instance before failing fast (3 full 22s polls).
RECONCILE_BUDGET_SECONDS = 66
_TRANSIENT_R2_CODES = frozenset({
    'ServiceUnavailable', 'SlowDown', 'InternalError', 'RequestTimeout',
    'RequestTimeoutException', 'BadGateway', 'GatewayTimeout',
    'Throttling', 'ThrottlingException', 'TooManyRequestsException',
    '408', '429', '500', '502', '503', '504',
})
_TRANSIENT_R2_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_NONTRANSIENT_R2_CODES = frozenset({
    '412', 'PreconditionFailed', 'AccessDenied', 'InvalidAccessKeyId',
    'SignatureDoesNotMatch', 'NoSuchBucket', 'BadDigest', 'InvalidDigest',
    'InvalidArgument', 'MalformedXML', 'EntityTooLarge',
})


class ReconcileBudget:
    """Thread-safe per-writer cap on cumulative reconciliation wait seconds."""

    def __init__(self, seconds=RECONCILE_BUDGET_SECONDS):
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
            raise ValueError('Reconciliation budget must be nonnegative')
        self.limit_seconds = float(seconds)
        self._remaining = float(seconds)
        self._exhausted = self._remaining <= 0
        self._lock = threading.Lock()

    @property
    def remaining_seconds(self):
        with self._lock:
            return self._remaining

    @property
    def exhausted(self):
        with self._lock:
            return self._exhausted

    def consume(self, wait):
        with self._lock:
            if self._exhausted or wait > self._remaining:
                self._exhausted = True
                return False
            self._remaining -= wait
            if self._remaining <= 0:
                self._exhausted = True
            return True


def _coerce_reconcile_budget(budget):
    if budget is None:
        return ReconcileBudget()
    if isinstance(budget, ReconcileBudget):
        return budget
    return ReconcileBudget(budget)


def _content_addressed_body_key(key):
    match = BODY.fullmatch(key) if isinstance(key, str) else None
    return match is not None and match[1] == match[2][:2]


def confirm_stored(existing, key, *, md5, size):
    """Return True when HEAD matches sent (size, md5), False when absent, or raise on byte mismatch."""
    if existing is None:
        return False
    try:
        observed_md5 = single_put_md5(existing.get('etag'))
    except ValueError as error:
        raise ValueError(f'Stored object differs from expected bytes: {key}') from error
    if type(existing.get('size')) is not int or existing['size'] != size or observed_md5 != md5.lower():
        raise ValueError(f'Stored object differs from expected bytes: {key}')
    return True


def reconcile_create(head, replay, key, *, md5, size, replay_recoverable,
                     head_recoverable=lambda _: False, waits=SETTLE_SECONDS, sleep=None, budget=None):
    """Poll HEAD across SETTLE_SECONDS (0, 2, 5, 15; 22s max per object) within the writer's
    RECONCILE_BUDGET_SECONDS (66s max total sleep per writer), then replay once only when HEAD
    established absence (404 or NoSuchKey)."""
    pause = time.sleep if sleep is None else sleep

    def lookup():
        try:
            existing = head(key)
        except Exception as error:
            if head_recoverable(error):
                return 'unknown'
            raise
        if existing is None:
            return 'absent'
        confirm_stored(existing, key, md5=md5, size=size)
        return 'stored'

    state = 'unknown'
    for wait in waits:
        if budget is not None and not budget.consume(wait):
            return False
        pause(wait)
        state = lookup()
        if state == 'stored':
            return True
    if state != 'absent':
        return False
    try:
        return bool(replay())
    except Exception as error:
        if not replay_recoverable(error):
            raise
        return lookup() == 'stored'


def _precondition_failed(error):
    from botocore.exceptions import ClientError
    return isinstance(error, ClientError) and error.response.get('Error', {}).get('Code') in {'412', 'PreconditionFailed'}


def _transient_r2_error(error):
    import ssl
    import urllib3.exceptions
    from botocore.exceptions import (
        ClientError, ConnectionError as BotoConnectionError,
        HTTPClientError, IncompleteReadError,
    )
    if isinstance(error, ClientError):
        code = error.response.get('Error', {}).get('Code')
        if code in _NONTRANSIENT_R2_CODES:
            return False
        status = error.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
        return code in _TRANSIENT_R2_CODES or status in _TRANSIENT_R2_STATUSES
    return isinstance(error, (
        ConnectionError, TimeoutError, ssl.SSLError, urllib3.exceptions.HTTPError,
        BotoConnectionError, HTTPClientError, IncompleteReadError,
    ))


class RawNameCollision(RuntimeError):
    """A receipt or provenance key was reused; the existing object is preserved."""


@dataclass(frozen=True)
class WriteResult:
    outcome: str
    suffix: str
    md5: str | None = None
    size: int | None = None


def validate_key(key, operation='create'):
    if operation != 'create':
        raise ValueError('Raw storage is create-only')
    if (not isinstance(key, str) or not key.startswith(RAW_PREFIXES) or '\\' in key
            or any(p in {'', '.', '..'} for p in key.split('/'))):
        raise ValueError('Invalid raw key')
    if key.startswith('bodies/'):
        match = BODY.fullmatch(key)
        if not match or match[1] != match[2][:2]:
            raise ValueError('Invalid body shard or SHA-256')


def validate_record(value):
    """Check every recorded URL, including nested observations and recovery evidence."""
    names = {row['parameter'].casefold() for row in credential_parameters()}

    def walk(node):
        if isinstance(node, str):
            urls = ([node] if node.lower().startswith(('http://', 'https://')) else
                    re.findall(r'https?://[^\s<>]+',node,re.I))
            for url in urls:
                parts = urlsplit(url)
                if parts.username is not None or parts.password is not None or any(
                        name.casefold() in names for name, _ in parse_qsl(parts.query, keep_blank_values=True)):
                    raise ValueError('Credential in recorded URL')
        elif isinstance(node, dict):
            for key, child in node.items():
                walk(key)
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)
    walk(value)


def prepare_stored(key, source, *, operation='create', expected_md5=None, expected_size=None, trust_expected=False):
    """Validate and hash already prepared bytes before storage I/O.

    For content-addressed `bodies/` keys, when `trust_expected=True` and the caller
    supplies a valid `expected_md5`, skip the redundant local MD5 scan and rely on
    the adapter's wire/copy checksum verification (`Content-MD5` + ETag on R2,
    in-flight copy digest on LocalAdapter).
    """
    validate_key(key, operation)
    if key.startswith(('receipts/', 'provenance/')):
        source.seek(0)
        encoded = source.read(2) == b'\x1f\x8b'
        source.seek(0)
        reader = gzip.GzipFile(fileobj=source) if encoded else source
        try:
            for line in reader:
                # This boundary checks public URLs. The receipt writer owns JSON
                # schema; opaque historical payloads remain valid storage inputs.
                text = line.decode('utf-8')
                validate_record(json.loads(text) if text.lstrip().startswith(('{', '[', '"')) else text)
        finally:
            if reader is not source:
                reader.close()
        source.seek(0)
    else:
        size = source.seek(0, os.SEEK_END)
        source.seek(0)
        if size > 5 * 1024**3:
            raise ValueError('Single-PUT size limit exceeded')
        if expected_size is not None and size != expected_size:
            raise ValueError('Prepared bytes differ from their qualified checksum or size')
        if expected_md5 is not None and trust_expected:
            md5 = single_put_md5(expected_md5)
            return dict(md5=md5, size=size)
    digest = hashlib.file_digest(source, 'md5')
    size = source.seek(0, os.SEEK_END)
    source.seek(0)
    if size > 5 * 1024**3:
        raise ValueError('Single-PUT size limit exceeded')
    if ((expected_md5 is not None and digest.hexdigest() != expected_md5.lower())
            or (expected_size is not None and size != expected_size)):
        raise ValueError('Prepared bytes differ from their qualified checksum or size')
    return dict(md5=digest.hexdigest(), size=size)


def write_result(key, created, *, md5, size):
    suffix = '.gz' if key.endswith('.gz') else '.pdf' if key.endswith('.pdf') else ''
    if not created and not key.startswith('bodies/'):
        raise RawNameCollision(f'Concurrent update or reused receipt name: {key}')
    return WriteResult('stored' if created else 'unchanged', suffix,
                       md5 if created else None, size if created else None)


def create_stored(adapter, key, source, media, *, encoding=None, operation='create',
                  expected_md5=None, expected_size=None, trust_expected=None):
    if trust_expected is None:
        trust_expected = bool(
            expected_md5 is not None
            and key.startswith('bodies/')
            and isinstance(adapter, (R2Adapter, LocalAdapter))
        )
    facts = prepare_stored(key, source, operation=operation, expected_md5=expected_md5,
                           expected_size=expected_size, trust_expected=trust_expected)
    created = adapter.create(key, source, media=media, encoding=encoding, **facts)
    return write_result(key, created, **facts)


async def create_stored_async(adapter, key, source, media):
    facts = prepare_stored(key, source)
    created = await adapter.create(key, source, media=media, encoding=None, **facts)
    return write_result(key, created, **facts)


INCOMPRESSIBLE_BINARY_MEDIA = frozenset({
    'application/pdf',
    'application/zip',
    'application/x-zip-compressed',
    'application/gzip',
    'application/x-gzip',
    'application/x-bzip2',
    'application/x-xz',
    'application/zstd',
    'image/jpeg',
    'image/jpg',
    'image/png',
    'image/gif',
    'image/webp',
    'image/avif',
    'video/mp4',
    'audio/mpeg',
    'font/woff',
    'font/woff2',
})


def is_incompressible_binary(media=None, head=None):
    """Return True for already-compressed binary MIME types or magic-byte signatures.

    Prevents prospective gzip double-encoding / redundant ``.gz`` copies when origins
    serve PDFs, ZIPs, MP4s, JPEGs, PNGs, or pre-compressed archives (even if mislabeled
    with a ``text/*`` Content-Type header). Existing live ``.gz``/``.pdf`` objects remain
    untouched and readable in-place.
    """
    token = (media or '').split(';', 1)[0].strip().lower()
    if token in INCOMPRESSIBLE_BINARY_MEDIA or token.startswith(('video/', 'audio/')):
        return True
    if head is not None:
        raw = bytes(head[:16])
        if (
            raw.startswith((
                b'%PDF-',
                b'PK\x03\x04',
                b'PK\x05\x06',
                b'PK\x07\x08',
                b'\x1f\x8b',
                b'\xff\xd8\xff',
                b'\x89PNG\r\n\x1a\n',
                b'GIF87a',
                b'GIF89a',
                b'\x28\xb5\x2f\xfd',
                b'\xfd7zXZ\x00',
                b'BZh',
            ))
            or (len(raw) >= 12 and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP')
            or (len(raw) >= 8 and raw[4:8] == b'ftyp')
        ):
            return True
    return False


def compressible(media, *, head=None):
    if is_incompressible_binary(media, head=head):
        return False
    media = (media or '').split(';', 1)[0].strip().lower()
    return media.startswith('text/') or media.endswith(('+xml', '+json')) or media in {
        'application/xml', 'application/json', 'application/x-ndjson', 'application/javascript'}


class BodyStore:
    def __init__(self, adapter, *, reconcile_budget=None):
        self.adapter, self.known, self._lock = adapter, {}, threading.Lock()
        self._other_body_copies = {}
        self._provenance_cache,self._provenance_acks,self._provenance_epoch={},{},0
        adapter_budget = getattr(adapter, 'reconcile_budget', None)
        if reconcile_budget is not None:
            budget = _coerce_reconcile_budget(reconcile_budget)
            if isinstance(adapter_budget, ReconcileBudget):
                adapter.reconcile_budget = budget
        elif isinstance(adapter_budget, ReconcileBudget):
            budget = adapter_budget
        else:
            budget = ReconcileBudget()
        self.reconcile_budget = budget

    def remember_provenance(self,public,custody):
        """Keep checked opaque cache metadata; each inventory still lists afresh."""
        if (not isinstance(custody,VerifiedFile) or custody.sha256!=public['sha256']
                or custody.size_bytes!=public['size']):
            raise ValueError('Provenance cache requires checked byte identity')
        custody._require_custody(public['path'])
        if isinstance(self.adapter,R2Adapter) and custody.get('md5')!=single_put_md5(public['etag']):
            raise ValueError('Provenance cache differs from its listed MD5')
        with self._lock:
            previous=self._provenance_cache.get(public['key'])
            if previous and any(previous[0][k]!=public[k] for k in ('sha256','size','etag')):
                raise ValueError('Previously checked raw provenance changed')
            acknowledgement=self._provenance_acks.get(public['key'])
            epoch=acknowledgement[2] if acknowledgement else 0
            if acknowledgement and (acknowledgement[1]!=public['size'] or
                    (public['etag'] is not None and acknowledgement[0]!=public['etag'])):
                raise ValueError('Provenance cache differs from its durable acknowledgment')
            self._provenance_cache[public['key']]=(dict(public),custody,epoch)

    def _remember_body(self, key, result):
        with self._lock:
            if result.size is None:
                # The snapshot writer can establish presence without qualifying metadata.
                self.known.setdefault(key, result)
                return result
            previous = self.known.get(key)
            if previous is not None and previous.suffix != result.suffix and previous.size is not None:
                self._other_body_copies[key] = previous
            self.known[key] = result
        return result

    def _remember_existing(self, key, suffix, metadata):
        size = metadata.get('size')
        if type(size) is not int or size < 0:
            raise ValueError(f'Invalid stored body size: {key}{suffix}')
        etag = metadata.get('etag')
        if suffix == '.gz' and isinstance(etag, str) and LEGACY_MULTIPART_ETAG.fullmatch(etag):
            # Older multipart objects use the reader's listed ETag for conditional reads.
            md5 = None
        else:
            try:
                md5 = single_put_md5(etag)
            except ValueError as error:
                raise ValueError(f'Invalid stored body MD5: {key}{suffix}') from error
        return self._remember_body(key, WriteResult('unchanged', suffix, md5, size))

    def _reference_body(self, key, suffix, *, missing='Missing stored body'):
        with self._lock:
            known = self.known.get(key)
            other = self._other_body_copies.get(key)
        if known is not None and known.suffix == suffix and known.size is not None:
            return replace(known, outcome='unchanged')
        if other is not None and other.suffix == suffix:
            return replace(self._remember_body(key, other), outcome='unchanged')
        metadata = self.adapter.head(key + suffix)
        if metadata is None:
            raise ValueError(f'{missing}: {key}{suffix}')
        return self._remember_existing(key, suffix, metadata)

    def reference(self, key, *, stored_suffix):
        """Verify an existing raw reference; recovery imports need no whole reread."""
        validate_key(key)
        if not key.startswith('bodies/') or key.endswith(('.gz','.pdf')) or stored_suffix not in {'','.gz'}:
            raise ValueError('Invalid retained body reference')
        return self._reference_body(key, stored_suffix, missing='Missing retained body reference')

    def existing(self, key, *, qualify_metadata=False):
        """Reuse the run cache or the legacy-key HEAD before attempting a create."""
        with self._lock:
            known = self.known.get(key)
        if known is not None:
            if qualify_metadata:
                return self._reference_body(key, known.suffix)
            return WriteResult('unchanged', known.suffix)
        metadata = self.adapter.head(key + '.gz')
        if metadata is None:
            return None
        if qualify_metadata:
            return self._remember_existing(key, '.gz', metadata)
        return self._remember_body(key, WriteResult('unchanged', '.gz'))

    def put_prepared(self, key, file, media, *, encoding=None, expected_md5=None, expected_size=None):
        """Use a caller's streaming compression without another compression pass."""
        validate_key(key)
        if not key.startswith('bodies/') or key.endswith(('.gz', '.pdf')):
            raise ValueError('Prepared body requires a suffix-free identity')
        result = self.existing(key)
        if result is None:
            with Path(file).open('rb') as source:
                result = create_stored(self.adapter, key, source, media, encoding=encoding,
                                       expected_md5=expected_md5, expected_size=expected_size)
            return self._remember_body(key, result)
        return result

    def put_pdf_copy(self, key, file, *, expected_md5, expected_size, operation='create'):
        """Create an uncompressed .pdf copy after checking HEAD; skip upload if already valid."""
        validate_key(key, operation)
        if not key.startswith('bodies/') or not key.endswith('.pdf'):
            raise ValueError('PDF copy requires a .pdf body key')
        if (not isinstance(expected_md5, str) or re.fullmatch('[0-9a-f]{32}', expected_md5) is None
                or type(expected_size) is not int or expected_size < 0):
            raise ValueError('PDF copy requires an explicit lowercase MD5 and byte size')

        def _verify_existing(metadata):
            try:
                observed_md5 = single_put_md5(metadata.get('etag')) if metadata is not None else None
            except ValueError as error:
                raise ValueError('Existing PDF copy differs from expected MD5 or size') from error
            if metadata is None or metadata.get('size') != expected_size or observed_md5 != expected_md5:
                raise ValueError('Existing PDF copy differs from expected MD5 or size')
            return WriteResult('unchanged', '.pdf', expected_md5, expected_size)

        existing = self.adapter.head(key)
        if existing is not None:
            return _verify_existing(existing)
        with Path(file).open('rb') as source:
            result = create_stored(self.adapter, key, source, 'application/pdf', operation=operation,
                                   expected_md5=expected_md5, expected_size=expected_size)
        if result.outcome == 'unchanged':
            return _verify_existing(self.adapter.head(key))
        return result

    def put(self, key, file, media, *, operation='create'):
        validate_key(key, operation)
        if not key.startswith('bodies/'):
            with Path(file).open('rb') as source:
                result=create_stored(self.adapter, key, source, media)
            if key.startswith('provenance/unreadable/'):
                with self._lock:
                    self._provenance_epoch+=1
                    self._provenance_acks[key]=(result.md5,result.size,self._provenance_epoch)
            return result
        if key.endswith(('.gz', '.pdf')):
            raise ValueError('New body writes require a suffix-free identity')
        result = self.existing(key, qualify_metadata=True)
        if result is None:
            with Path(file).open('rb') as probe:
                head = probe.read(16)
            if compressible(media, head=head):
                with Path(file).open('rb') as source, tempfile.TemporaryFile() as prepared:
                    identity = hashlib.sha256()
                    with gzip.GzipFile(filename='', fileobj=prepared, mode='wb', compresslevel=6, mtime=0) as zipped:
                        while chunk := source.read(1024**2):
                            identity.update(chunk)
                            zipped.write(chunk)
                    if identity.hexdigest() != key.rsplit('/',1)[1]:
                        raise ValueError('Original body identity differs from its key')
                    prepared.seek(0)
                    result = create_stored(self.adapter, key, prepared, media, encoding='gzip')
            else:
                with Path(file).open('rb') as source:
                    identity = hashlib.sha256()
                    md5 = hashlib.md5()
                    size = 0
                    while chunk := source.read(1024**2):
                        identity.update(chunk)
                        md5.update(chunk)
                        size += len(chunk)
                    if identity.hexdigest() != key.rsplit('/',1)[1]:
                        raise ValueError('Original body identity differs from its key')
                    if size > 5 * 1024**3:
                        raise ValueError('Single-PUT size limit exceeded')
                    source.seek(0)
                    created = self.adapter.create(key, source, media=media, encoding=None,
                                                  md5=md5.hexdigest(), size=size)
                    result = write_result(key, created, md5=md5.hexdigest(), size=size)
            if result.outcome == 'unchanged':
                return self._reference_body(key, result.suffix)
            return self._remember_body(key, result)
        return result


class R2Source:
    def __init__(self, client, bucket):
        self.client, self.bucket = client, bucket

    def listing(self,prefix='bodies/',*,preserve_etags=False):
        pages=self.client.get_paginator('list_objects_v2').paginate(Bucket=self.bucket,Prefix=prefix)
        for page in pages:
            for obj in page.get('Contents',[]):
                yield dict(key=obj['Key'],size=obj['Size'],
                    etag=obj['ETag'] if preserve_etags else obj['ETag'].strip('"'))

    def get(self,key,*,if_match=None):
        options={} if if_match is None else dict(IfMatch=if_match if if_match.startswith('"')
            and if_match.endswith('"') else '"'+if_match+'"')
        return self.client.get_object(Bucket=self.bucket,Key=key,**options)


class R2Adapter(R2Source):
    def __init__(self, client, bucket, *, reconcile_budget=None):
        super().__init__(client, bucket)
        self.reconcile_budget = _coerce_reconcile_budget(reconcile_budget)

    def head(self, key):
        from botocore.exceptions import ClientError
        try:
            value = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in {'404', 'NoSuchKey'}:
                return None
            raise
        if 'ContentLength' not in value or 'ETag' not in value:
            raise ValueError(f'Missing HEAD metadata: {key}')
        etag = value['ETag']
        if not isinstance(etag, str):
            raise ValueError(f'Invalid HEAD ETag: {key}')
        if etag.startswith('"') and etag.endswith('"') and etag.count('"') == 2:
            etag = etag[1:-1]
        return dict(size=value['ContentLength'], etag=etag)

    def parameters(self, key, source, *, media, encoding, md5, size):
        options = dict(ContentEncoding=encoding) if encoding else {}
        if key.endswith('.pdf'):
            options.update(ContentDisposition='inline', CacheControl='public, max-age=31536000, immutable')
        if isinstance(source, io.BytesIO):
            body = source.getvalue()
        else:
            body = source
            options['ContentLength'] = size
        return dict(Bucket=self.bucket, Key=key, Body=body, ContentType=media,
                    IfNoneMatch='*', ContentMD5=base64.b64encode(bytes.fromhex(md5)).decode(), **options)

    @staticmethod
    def verify(result, md5):
        if result['ETag'].strip('"') != md5:
            raise ValueError('Upload checksum mismatch')
        return True

    def create(self, key, source, **facts):
        """Create one object conditionally; reconcile transient ambiguity only for content-addressed
        bodies within 22s per object (SETTLE_SECONDS) and 66s total per writer (RECONCILE_BUDGET_SECONDS)."""
        def replay():
            source.seek(0)
            return self.verify(self.client.put_object(**self.parameters(key, source, **facts)), facts['md5'])

        try:
            result = self.client.put_object(**self.parameters(key, source, **facts))
        except Exception as error:
            if _precondition_failed(error):
                return False
            if not _content_addressed_body_key(key) or not _transient_r2_error(error):
                raise
            if not reconcile_create(
                self.head,
                replay,
                key,
                md5=facts['md5'],
                size=facts['size'],
                replay_recoverable=lambda exc: _precondition_failed(exc) or _transient_r2_error(exc),
                head_recoverable=_transient_r2_error,
                budget=self.reconcile_budget,
            ):
                raise
            return True
        return self.verify(result, facts['md5'])


class AsyncR2Adapter(R2Adapter):
    async def create(self, key, source, **facts):
        from botocore.exceptions import ClientError
        try:
            result = await self.client.put_object(**self.parameters(key, source, **facts))
        except ClientError as error:
            if error.response['Error']['Code'] in {'412', 'PreconditionFailed'}:
                return False
            raise
        return self.verify(result, facts['md5'])


class LocalAdapter:
    def __init__(self, root, *, durable_fsync=None):
        self.root = Path(root)
        self.durable_fsync = durable_fsync

    def head(self, key):
        path = self.root / key
        try:
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'md5').hexdigest()
                return dict(size=source.tell(), etag=digest)
        except FileNotFoundError:
            return None

    def get(self, key, *, if_match=None):
        path = self.root / key
        source = path.open('rb')
        try:
            digest = hashlib.file_digest(source, 'md5').hexdigest()
            size = source.tell()
            source.seek(0)
            if if_match is not None and single_put_md5(if_match) != digest:
                raise ValueError('Local object ETag mismatch')
            return dict(Body=source, ContentLength=size, ETag=digest)
        except BaseException:
            source.close()
            raise

    def create(self, key, source, *, media, encoding, md5, size):
        from congress_api.retention.provenance import ephemeral_fsync_enabled
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        sync = ephemeral_fsync_enabled(self.durable_fsync)
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            hasher = hashlib.md5()
            written = 0
            with os.fdopen(fd, 'wb') as destination:
                while chunk := source.read(1024**2):
                    hasher.update(chunk)
                    destination.write(chunk)
                    written += len(chunk)
                if hasher.hexdigest() != md5 or written != size:
                    raise ValueError('Local upload checksum mismatch')
                destination.flush()
                if sync:
                    os.fsync(destination.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                return False
            if sync:
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return True
        finally:
            Path(temporary).unlink(missing_ok=True)

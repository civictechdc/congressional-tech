"""Typed public receipts: source bodies first, then one create-only receipt."""
from datetime import date
from dataclasses import replace
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
import time

from congress_api.lake.receipt_metadata import document_status, empty_body, whole_range
from congress_api.models.raw_fetch import FetchResult
from congress_api.parsers.source_family import family as source_family
from congress_api.retention.archive_expander import expand_archive
from congress_api.retention.body_store import (
    R2Adapter, RECONCILE_BUDGET_SECONDS, RawNameCollision, ReconcileBudget, SETTLE_SECONDS,
    _coerce_reconcile_budget, _transient_r2_error, confirm_stored, reconcile_create, validate_record,
)
from congress_api.retention.receipt_privacy import public_receipt, refuse_local_paths
from congress_api.retention.sniff import read_sniff_file, SniffResourceError

HEADERS = frozenset('content-type content-length content-disposition content-range last-modified etag content-encoding retry-after date cache-control accept-ranges'.split())
TOKEN = re.compile(r'[A-Za-z0-9_.-]+')
ERROR_CODE = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,79}')


def _part(value):
    return isinstance(value,str) and TOKEN.fullmatch(value) and value not in {'.','..'}


def _identity(identity):
    if (set(identity) != {'job','commit','lockfile_digest'}
            or not isinstance(identity['job'],str) or not identity['job']
            or re.fullmatch(r'[0-9a-f]{40}',identity['commit']) is None
            or re.fullmatch(r'[0-9a-f]{64}',identity['lockfile_digest']) is None):
        raise ValueError('Invalid receipt writer identity')
    return dict(identity)


def outcome(attempt, stored):
    """Use transfer/status facts, with body-store results only for good fetches."""
    if 'retry-after' in attempt.headers or attempt.http_status in {429,503}:
        return 'retry_later'
    if attempt.complete and (attempt.http_status == 304 or (
            attempt.http_status == 200 and attempt.error == 'validator_unchanged'
            and attempt.body is None and 'content-range' not in attempt.headers)):
        return 'unchanged'
    if not attempt.complete or attempt.error:
        return 'size_limit' if attempt.error in {'size_limit','response_limit','source_response_limit'} else 'request_failed'
    if attempt.http_status is not None and 200 <= attempt.http_status < 300:
        if stored is None:
            raise ValueError('Complete successful attempt has no body')
        # A 202 or an empty body is a failed attempt, not a document (ct-c6b0, ct-3l1c).
        if (not document_status(attempt.http_status) or empty_body(attempt.body.sha256,attempt.body.size)
                or attempt.http_status == 206 and not whole_range(attempt.headers.get('content-range'))):
            return 'failed'
        return stored.outcome
    return 'failed'


def _inspect_stored(body):
    """Enrich uninspected transfer facts only after body storage has succeeded."""
    if body.path is None or any(value is not None for value in (
            body.sniffed_format,body.sniff_version,body.intact,body.sniff_error)):
        return body
    try:
        reading=read_sniff_file(body.path)
    except (OSError,SniffResourceError) as error:
        code=getattr(error,'error_type',None)
        return replace(body,sniff_error=code if isinstance(code,str) and ERROR_CODE.fullmatch(code)
                       else type(error).__name__)
    if reading['status']!='completed':
        return replace(body,sniff_error=reading['error_type'] or reading['status'])
    return replace(body,sniffed_format=reading['format'],sniff_version=reading['parser_version'],
                   intact=reading['intact'],sniff_error=reading['error_type'])


class ReceiptWriter:
    _BATCH_KEY_RE = re.compile(r'-batch-(\d{6,})\.jsonl\.gz$')

    def __init__(self, store, *, identity, run_id, write_date, archive_limits, reconcile_budget=None,
                 batch_size=None, durable_fsync=None):
        self.identity = _identity(identity)
        if not _part(run_id) or date.fromisoformat(write_date).isoformat() != write_date:
            raise ValueError('Receipt needs a fresh run ID and UTC write date')
        if batch_size is not None and (type(batch_size) is not int or batch_size < 1):
            raise ValueError('Receipt batch_size must be a positive integer or None')
        self.store, self.run_id, self.write_date = store,run_id,write_date
        self.archive_limits, self.sequence = archive_limits,0
        self.batch_size = batch_size
        self.durable_fsync = durable_fsync
        self._lock, self._archive_lock = threading.Lock(), threading.Lock()
        self._pending = {}
        self._retry_batches = {}
        self._batch_seq = {}
        self._flushed_keys = set()
        store_budget = getattr(store, 'reconcile_budget', None)
        if reconcile_budget is not None:
            budget = _coerce_reconcile_budget(reconcile_budget)
            if isinstance(store_budget, ReconcileBudget):
                store.reconcile_budget = budget
                adapter = getattr(store, 'adapter', None)
                if isinstance(getattr(adapter, 'reconcile_budget', None), ReconcileBudget):
                    adapter.reconcile_budget = budget
        elif isinstance(store_budget, ReconcileBudget):
            budget = store_budget
        else:
            budget = ReconcileBudget()
        self.reconcile_budget = budget

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.flush()

    @property
    def flushed_keys(self):
        with self._lock:
            return frozenset(self._flushed_keys)

    def advance_batch_sequence(self, existing_keys):
        """Advance per-family batch counters past any prior batch keys from this run."""
        prefix_tail = f'/{self.write_date}/{self.run_id}-batch-'
        with self._lock:
            for key in existing_keys:
                if not isinstance(key, str) or not key.startswith('receipts/') or prefix_tail not in key:
                    continue
                family = key[len('receipts/'):].split(prefix_tail, 1)[0]
                match = self._BATCH_KEY_RE.search(key)
                if match is not None:
                    seen = int(match.group(1))
                    if seen >= self._batch_seq.get(family, 1):
                        self._batch_seq[family] = seen + 1

    def _batch_key_unlocked(self, family):
        seq = self._batch_seq.get(family, 1)
        return f'receipts/{family}/{self.write_date}/{self.run_id}-batch-{seq:06d}.jsonl.gz'

    def _upload_batch(self, key, lines):
        payload = ''.join(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n' for item in lines).encode()
        raw = gzip.compress(payload, compresslevel=6, mtime=0)
        expected = dict(md5=hashlib.md5(raw).hexdigest(), size=len(raw))
        is_r2 = isinstance(self.store.adapter, R2Adapter)
        with TemporaryDirectory(prefix='raw-receipt-batch-') as temporary:
            path = Path(temporary) / 'receipt-batch.jsonl.gz'
            path.write_bytes(raw)
            try:
                self.store.put(key, path, 'application/x-ndjson')
            except RawNameCollision:
                if not confirm_stored(self.store.adapter.head(key), key, **expected):
                    raise
            except Exception as error:
                recoverable = _transient_r2_error(error) if is_r2 else not isinstance(error, ValueError)
                if not recoverable or not self._settled(key, path, raw):
                    raise
        with self._lock:
            self._flushed_keys.add(key)
        return key

    def _restore_failed_batch(self, family, seq, key, lines):
        """Restore a failed batch upload so a subsequent flush() retries the exact key and lines."""
        with self._lock:
            if (family is not None and seq is not None
                    and not self._pending.get(family)
                    and self._batch_seq.get(family) == seq + 1):
                self._pending[family] = lines
                self._batch_seq[family] = seq
            else:
                self._retry_batches[key] = lines

    def flush(self):
        """Upload all buffered multi-line receipt batches as one `.jsonl.gz` object per family.

        Attempts every pending family batch; if any family upload fails, preserves its buffered
        lines under its reserved batch key for retry, continues flushing all remaining healthy
        families, and re-raises the first error once all pending families have been attempted.
        """
        with self._lock:
            work = [(None, None, key, self._retry_batches.pop(key)) for key in sorted(self._retry_batches)]
            for family in sorted(self._pending):
                if not self._pending[family]:
                    continue
                lines = self._pending.pop(family)
                seq = self._batch_seq.get(family, 1)
                key = self._batch_key_unlocked(family)
                self._batch_seq[family] = seq + 1
                work.append((family, seq, key, lines))
        flushed = []
        first_error = None
        for family, seq, key, lines in work:
            try:
                self._upload_batch(key, lines)
            except Exception as error:
                self._restore_failed_batch(family, seq, key, lines)
                if first_error is None:
                    first_error = error
            else:
                flushed.append(key)
        if first_error is not None:
            raise first_error
        return flushed

    def write(self, result: FetchResult, *, family=None, observations=(), mode='fetch', recovery_evidence=None, fidelity=None,
              operation_id=None, freeze_dir=None):
        if (operation_id is None) != (freeze_dir is None):
            raise ValueError('Stable receipt needs an operation ID and freeze directory')
        if operation_id is not None:
            if not _part(operation_id):
                raise ValueError('Invalid stable receipt operation ID')
            frozen=Path(freeze_dir)/operation_id
            if (frozen/'receipt.gz').exists() and not (frozen/'receipt.json').exists():
                raw=(frozen/'receipt.gz').read_bytes()
                prepared=json.loads(gzip.decompress(raw))
                key=f"receipts/{prepared['family']}/{self.write_date}/{prepared['run_id']}-{operation_id}.jsonl.gz"
                self._durable_file(frozen/'receipt.json',json.dumps(dict(key=key,sha256=hashlib.sha256(raw).hexdigest()),separators=(',',':')).encode(),durable_fsync=self.durable_fsync)
            if (frozen/'receipt.json').exists():
                return self._apply_frozen(frozen,result=result)
        final = result.final
        family = family or source_family(url=final.requested_url)
        if not family or not all(_part(part) for part in family.split('/')):
            raise ValueError('Invalid receipt source family')
        if mode not in {'fetch','retained_import'} or mode == 'retained_import' and recovery_evidence is None:
            raise ValueError('Recovery import requires recovery evidence')
        fidelity = fidelity or ('retained-file' if mode == 'retained_import' else 'exact-bytes')
        if fidelity not in {'exact-bytes','saved-text','saved-record','retained-file'}:
            raise ValueError('Invalid capture fidelity')
        attempts = (final,*result.prior_attempts)
        if any(a.body is not None and a.body.path is None and
               (mode != 'retained_import' or a.body.stored_suffix not in {'','.gz'}) for a in attempts):
            raise ValueError('Only retained imports can reference an existing raw body')
        codes = [a.error for a in attempts]+[a.body.sniff_error for a in attempts if a.body]
        if any(code is not None and (not isinstance(code,str) or not ERROR_CODE.fullmatch(code)) for code in codes):
            raise ValueError('Invalid stable raw error code')
        line = dict(run_id=self.run_id,mode=mode,family=family,requested_url=final.requested_url,
            url=final.url,retrieved_at=final.retrieved_at,http_status=final.http_status,
            provider_status=final.provider_status,outcome=None,transport=final.transport,
            response_headers={k:v for k,v in final.headers.items() if k in HEADERS},
            redirects=list(final.redirects),prior_attempts=[dict(url=a.url,retrieved_at=a.retrieved_at,
                transport=a.transport,http_status=a.http_status,sha256=a.body.sha256 if a.body else None)
                for a in result.prior_attempts],source_context=dict(observations=list(observations)),
            writer=self.identity,captures=[])
        if final.error is not None:
            line['error_type'] = final.error
        if recovery_evidence is not None:
            line.update(publisher_requested=False,recovery_evidence=recovery_evidence)
        # Refuse every attempt URL, including redirects and observations, before
        # reading/expanding bodies or calling the raw adapter.
        validate_record([line,*[dict(requested_url=a.requested_url,url=a.url,redirects=list(a.redirects)) for a in attempts]])
        line = public_receipt(line)
        # Refuse a local path before any body is stored, so no body lacks its creating line.
        # Captures added below carry only member names and URLs, which are never local paths.
        refuse_local_paths(line)
        final_write = None
        batch_upload = None
        with TemporaryDirectory(prefix='raw-receipt-',dir=Path(freeze_dir).parent if freeze_dir is not None else None) as temporary:
            temporary = Path(temporary)
            if operation_id is not None:
                from congress_api.retention.provenance import durable_json
                durable_json(temporary/'capture-owner.json',dict(kind='receipt-scratch-v1',operation_id=operation_id),durable_fsync=self.durable_fsync)
            for attempt_index, attempt in enumerate(attempts):
                if attempt.body is None:
                    continue
                body = attempt.body
                key = f'bodies/sha256/{body.sha256[:2]}/{body.sha256}'
                stored = (self.store.reference(key,stored_suffix=body.stored_suffix) if body.path is None else
                          self.store.put(key,body.path,body.media_type or 'application/octet-stream'))
                body = _inspect_stored(body)
                if attempt_index == 0:
                    final_write = stored
                capture = self._capture(body,attempt,attempt_index,stored,None,None,fidelity)
                line['captures'].append(capture)
                if (body.path is not None and body.sniff_error is None and attempt.complete
                        and self.archive_limits is not None
                        and body.sniffed_format not in {'pdf','html','xml','json','text','image'}):
                    with self._archive_lock:
                        expansion = expand_archive(body.path,directory=temporary/str(attempt_index),limits=self.archive_limits)
                        capture['expansion'] = expansion.status
                        for member in expansion.members:
                            member_key = f'bodies/sha256/{member.body.sha256[:2]}/{member.body.sha256}'
                            try:
                                retained = self.store.put(member_key,member.body.path,
                                                          member.body.media_type or 'application/octet-stream')
                            finally:
                                member.body.path.unlink(missing_ok=True)
                            line['captures'].append(self._capture(member.body,attempt,attempt_index,retained,
                                                                  member.member_path,member.entry_index,fidelity))
            line['outcome'] = outcome(final,final_write)
            if self.batch_size is not None:
                with self._lock:
                    seq = self._batch_seq.get(family, 1)
                    key = self._batch_key_unlocked(family)
                    buf = self._pending.setdefault(family, [])
                    buf.append(line)
                    if len(buf) >= self.batch_size:
                        batch_upload = (family, seq, key, self._pending.pop(family))
                        self._batch_seq[family] = seq + 1
            else:
                if operation_id is None:
                    with self._lock:
                        self.sequence += 1
                        seq = self.sequence
                    key = f'receipts/{family}/{self.write_date}/{self.run_id}-{seq:06d}.jsonl.gz'
                else:
                    key = f'receipts/{family}/{self.write_date}/{self.run_id}-{operation_id}.jsonl.gz'
                path = temporary/'receipt.jsonl.gz'
                payload = (json.dumps(line,ensure_ascii=False,separators=(',',':'))+'\n').encode()
                raw_gz = gzip.compress(payload,compresslevel=6,mtime=0)
                path.write_bytes(raw_gz)
                if operation_id is not None:
                    from congress_api.retention.provenance import ephemeral_fsync_enabled
                    frozen.mkdir(parents=True,exist_ok=True)
                    self._durable_file(frozen/'receipt.gz',raw_gz,durable_fsync=self.durable_fsync)
                    self._durable_file(frozen/'receipt.json',json.dumps(dict(key=key,sha256=hashlib.sha256(raw_gz).hexdigest()),
                        separators=(',',':')).encode(),durable_fsync=self.durable_fsync)
                    if ephemeral_fsync_enabled(self.durable_fsync):
                        directory=os.open(frozen,os.O_RDONLY)
                        try:os.fsync(directory)
                        finally:os.close(directory)
                        directory=os.open(frozen.parent,os.O_RDONLY)
                        try:os.fsync(directory)
                        finally:os.close(directory)
                else:
                    self.store.put(key,path,'application/x-ndjson')
        if batch_upload is not None:
            b_family, b_seq, b_key, b_lines = batch_upload
            try:
                self._upload_batch(b_key, b_lines)
            except Exception:
                self._restore_failed_batch(b_family, b_seq, b_key, b_lines)
                raise
        elif self.batch_size is None and operation_id is not None:
            # Finish scratch cleanup before uploading the durable receipt.
            return self._apply_frozen(frozen)
        return key,line

    @staticmethod
    def _durable_file(path, data, *, durable_fsync=None):
        from uuid import uuid4
        from congress_api.retention.provenance import ephemeral_fsync_enabled
        sync = ephemeral_fsync_enabled(durable_fsync)
        temporary=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
        with temporary.open('xb') as stream:
            stream.write(data)
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
        os.replace(temporary,path)
        if sync:
            descriptor=os.open(path.parent,os.O_RDONLY)
            try:os.fsync(descriptor)
            finally:os.close(descriptor)

    def _apply_frozen(self, frozen, *, result=None):
        metadata=json.loads((frozen/'receipt.json').read_text())
        path=frozen/'receipt.gz'
        raw=path.read_bytes()
        if set(metadata)!={'key','sha256'} or hashlib.sha256(raw).hexdigest()!=metadata['sha256']:
            raise ValueError('Frozen receipt identity changed')
        line=json.loads(gzip.decompress(raw))
        if result is not None:
            final=result.final
            captures=[c for c in line['captures'] if c['attempt']==0 and c['member_path'] is None]
            body_identity=(final.body.sha256,final.body.size) if final.body else None
            frozen_identity=(captures[0]['sha256'],captures[0]['bytes']) if captures else None
            if (line['requested_url']!=final.requested_url or line['retrieved_at']!=final.retrieved_at
                    or line['url']!=final.url or line['transport']!=final.transport or line['http_status']!=final.http_status
                    or body_identity!=frozen_identity):
                raise ValueError('Stable receipt operation was reused for another attempt')
        refuse_local_paths(line)
        expected=dict(md5=hashlib.md5(raw).hexdigest(),size=len(raw))
        is_r2=isinstance(self.store.adapter,R2Adapter)
        try:
            self.store.put(metadata['key'],path,'application/x-ndjson')
        except RawNameCollision:
            if not confirm_stored(self.store.adapter.head(metadata['key']),metadata['key'],**expected):
                raise
        except Exception as error:
            recoverable=_transient_r2_error(error) if is_r2 else not isinstance(error,ValueError)
            if not recoverable or not self._settled(metadata['key'],path,raw):
                raise
        return metadata['key'],line

    # Per-object backoff (22s max) and per-writer cumulative sleep budget (66s max).
    SETTLE_SECONDS=SETTLE_SECONDS
    RECONCILE_BUDGET_SECONDS=RECONCILE_BUDGET_SECONDS

    def _settled(self, key, path, raw):
        """Confirm or replay an explicitly frozen receipt within 22s per object (SETTLE_SECONDS)
        and 66s total per writer (RECONCILE_BUDGET_SECONDS)."""
        is_r2=isinstance(self.store.adapter,R2Adapter)
        return reconcile_create(
            self.store.adapter.head,
            lambda:self.store.put(key,path,'application/x-ndjson'),
            key,
            md5=hashlib.md5(raw).hexdigest(),
            size=len(raw),
            replay_recoverable=(
                (lambda exc:isinstance(exc,RawNameCollision) or _transient_r2_error(exc))
                if is_r2 else (lambda exc:not isinstance(exc,ValueError))
            ),
            head_recoverable=_transient_r2_error if is_r2 else (lambda exc:isinstance(exc,OSError)),
            waits=self.SETTLE_SECONDS,
            sleep=time.sleep,
            budget=self.reconcile_budget,
        )

    @staticmethod
    def _capture(body,attempt,index,stored,member_path,entry_index,fidelity):
        pointer = ['content','body'] if index == 0 else ['prior_attempts',index-1,'content','body']
        if member_path is not None:
            pointer = [*pointer[:-2],'archive_members',entry_index,'content','body']
        capture = dict(pointer=pointer,attempt=index,complete=attempt.complete,
            context_url=attempt.url,member_path=member_path,entry_index=entry_index,expansion=None,
            sha256=body.sha256,bytes=body.size,media_type=body.media_type,sniffed_format=body.sniffed_format,
            sniff_version=body.sniff_version,intact=body.intact,stored_suffix=stored.suffix,fidelity=fidelity)
        if body.sniff_error is not None:
            capture['sniff_error'] = body.sniff_error
        if stored.md5 is not None:
            capture['stored_md5'] = stored.md5
        if stored.size is not None:
            capture['stored_bytes'] = stored.size
        return capture

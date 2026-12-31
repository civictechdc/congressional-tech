"""Tests for verified explorer-staged.json -> explorer-live.json promotion."""
from __future__ import annotations

import gzip
from hashlib import md5, sha256
import importlib.util
from io import BytesIO
import json
from pathlib import Path

from botocore.exceptions import ClientError
import pytest

from viewer_publication import archive_publish

ROOT = Path(__file__).resolve().parents[3]


class ExplorerStore:
    """Minimal in-memory R2 store supporting get/put/head/delete/list with gzip metadata."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, dict]] = {}
        self.events: list[tuple[str, str]] = []
        self.put_conditions: dict[str, dict] = {}

    def put_object(self, *, Bucket, Key, Body, ContentType='application/octet-stream',
                   CacheControl='', ContentEncoding=None, **kwargs):
        data = bytes(Body)
        if 'IfNoneMatch' in kwargs and kwargs['IfNoneMatch'] == '*' and Key in self.objects:
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}, 'ResponseMetadata': {'HTTPStatusCode': 412}}, 'PutObject')
        if 'IfMatch' in kwargs:
            current_etag = self.objects[Key][1]['ETag'] if Key in self.objects else None
            if current_etag != kwargs['IfMatch']:
                raise ClientError({'Error': {'Code': 'PreconditionFailed'}, 'ResponseMetadata': {'HTTPStatusCode': 412}}, 'PutObject')
        self.put_conditions[Key] = {k: kwargs[k] for k in ('IfMatch', 'IfNoneMatch') if k in kwargs}
        meta = {
            'ContentLength': len(data),
            'ContentType': ContentType,
            'CacheControl': CacheControl,
            'ETag': f'"{md5(data).hexdigest()}"',
        }
        if ContentEncoding:
            meta['ContentEncoding'] = ContentEncoding
        self.objects[Key] = (data, meta)
        self.events.append(('put', Key))
        return {'ETag': meta['ETag']}

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': 'NoSuchKey'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'GetObject')
        data, meta = self.objects[Key]
        resp = dict(meta, Body=BytesIO(data))
        return resp

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': '404'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
        _, meta = self.objects[Key]
        return dict(meta)

    def delete_object(self, *, Bucket, Key):
        self.events.append(('delete', Key))
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': 'NoSuchKey'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'DeleteObject')
        del self.objects[Key]

    def get_paginator(self, name):
        store = self

        class Paginator:
            def paginate(self, *, Bucket, Prefix=''):
                contents = [
                    {'Key': k, 'Size': meta['ContentLength'], 'ETag': meta['ETag']}
                    for k, (_, meta) in sorted(store.objects.items())
                    if k.startswith(Prefix)
                ]
                yield {'Contents': contents}

        return Paginator()


def _seed_explorer_stage(store: ExplorerStore, *, release_id: str, gzip_selector: bool = True,
                         scope: str = 'archive', selector_release: str | None = None,
                         selector_root: str | None = None, bundle_bytes: bytes = b'fake-tarball-bytes'):
    index_sha = '1' * 64
    record_pool = '2' * 64
    record_root = '3' * 64
    bundle_sha = sha256(bundle_bytes).hexdigest()
    selector_obj = {
        'scope': scope,
        'release_id': release_id if selector_release is None else selector_release,
        'root': {'sha256': record_root if selector_root is None else selector_root, 'path': f'objects/{record_root}.json'},
    }
    selector_raw = json.dumps(selector_obj, sort_keys=True, separators=(',', ':')).encode('utf-8')
    selector_sha = sha256(selector_raw).hexdigest()
    bundle_key = archive_publish.explorer_bundle_key(release_id, index_sha)
    selector_key = archive_publish.explorer_selector_key(record_pool, record_root)
    store.put_object(Bucket='b', Key=bundle_key, Body=bundle_bytes, ContentType='application/gzip')
    stored_selector = gzip.compress(selector_raw, mtime=0) if gzip_selector else selector_raw
    store.put_object(
        Bucket='b', Key=selector_key, Body=stored_selector,
        ContentType='application/json',
        ContentEncoding='gzip' if gzip_selector else None,
    )
    pointer = {
        'version': 1,
        'release_id': release_id,
        'index_sha256': index_sha,
        'bundle_sha256': bundle_sha,
        'bundle_size': len(bundle_bytes),
        'record_pool': record_pool,
        'record_root': record_root,
        'selector_sha256': selector_sha,
        'staged_at': '2026-12-21T00:00:00Z',
    }
    store.put_object(
        Bucket='b', Key=archive_publish.EXPLORER_STAGED_POINTER,
        Body=json.dumps(pointer).encode('utf-8'),
        ContentType='application/json', CacheControl='no-store',
    )
    return pointer, bundle_key, selector_key


def test_validate_explorer_pointer_checks_all_shas_and_size():
    valid = {
        'version': 1,
        'release_id': 'a' * 64,
        'index_sha256': 'b' * 64,
        'bundle_sha256': 'c' * 64,
        'bundle_size': 42,
        'record_pool': 'd' * 64,
        'record_root': 'e' * 64,
        'selector_sha256': 'f' * 64,
    }
    assert archive_publish.validate_explorer_pointer(valid)['release_id'] == 'a' * 64
    for bad in (
        dict(valid, release_id='not-hex'),
        dict(valid, selector_sha256='A' * 64),
        dict(valid, bundle_size=0),
        dict(valid, bundle_size=True),
        dict(valid, extra='nope'),
    ):
        with pytest.raises(ValueError):
            archive_publish.validate_explorer_pointer(bad)


def test_promote_staged_explorer_pointer_absent_or_other_release_leaves_live_untouched():
    store = ExplorerStore()
    existing_live = b'{"version":1,"existing":true}'
    store.put_object(Bucket='b', Key=archive_publish.EXPLORER_LIVE_POINTER, Body=existing_live,
                     ContentType='application/json', CacheControl='no-store')

    # Absent staged pointer is a no-op.
    assert archive_publish.promote_staged_explorer_pointer(store, bucket='b', release_id='a' * 64) is None
    assert store.objects[archive_publish.EXPLORER_LIVE_POINTER][0] == existing_live

    # Different release leaves both live and staged pointers untouched.
    _seed_explorer_stage(store, release_id='9' * 64)
    res = archive_publish.promote_staged_explorer_pointer(store, bucket='b', release_id='a' * 64)
    assert res == {'status': 'skipped', 'reason': 'release_mismatch', 'staged_release_id': '9' * 64}
    assert store.objects[archive_publish.EXPLORER_LIVE_POINTER][0] == existing_live
    assert archive_publish.EXPLORER_STAGED_POINTER in store.objects


def test_promote_staged_explorer_pointer_verifies_bundle_and_gzip_selector_then_swaps():
    store = ExplorerStore()
    rid = 'a' * 64
    pointer, _, _ = _seed_explorer_stage(store, release_id=rid, gzip_selector=True)
    res = archive_publish.promote_staged_explorer_pointer(store, bucket='b', release_id=rid)
    assert res['status'] == 'promoted'
    assert res['release_id'] == rid
    assert res['selector_sha256'] == pointer['selector_sha256']
    assert store.put_conditions[archive_publish.EXPLORER_LIVE_POINTER] == {'IfNoneMatch': '*'}
    assert archive_publish.EXPLORER_STAGED_POINTER not in store.objects
    raw, meta = store.objects[archive_publish.EXPLORER_LIVE_POINTER]
    assert meta['CacheControl'] == 'no-store'
    live = json.loads(raw)
    assert live['release_id'] == rid and 'staged_at' not in live and 'promoted_at' in live

    # Replacing an existing explorer-live.json uses IfMatch with its observed ETag.
    existing_etag = meta['ETag']
    rid2 = 'b' * 64
    _seed_explorer_stage(store, release_id=rid2, gzip_selector=True)
    res2 = archive_publish.promote_staged_explorer_pointer(store, bucket='b', release_id=rid2)
    assert res2['status'] == 'promoted'
    assert store.put_conditions[archive_publish.EXPLORER_LIVE_POINTER] == {'IfMatch': existing_etag}


@pytest.mark.parametrize('mode', [
    'corrupt_json', 'missing_bundle', 'bundle_size_mismatch', 'bundle_sha_mismatch',
    'selector_sha_mismatch', 'selector_scope', 'selector_release', 'selector_root',
])
def test_promote_staged_explorer_pointer_fails_closed_without_modifying_live(mode):
    store = ExplorerStore()
    rid = 'a' * 64
    existing_live = b'{"version":1,"kept":true}'
    store.put_object(Bucket='b', Key=archive_publish.EXPLORER_LIVE_POINTER, Body=existing_live,
                     ContentType='application/json', CacheControl='no-store')

    pointer, bundle_key, _ = _seed_explorer_stage(
        store,
        release_id=rid,
        scope='other' if mode == 'selector_scope' else 'archive',
        selector_release='f' * 64 if mode == 'selector_release' else rid,
        selector_root='e' * 64 if mode == 'selector_root' else '3' * 64,
    )
    if mode == 'corrupt_json':
        store.put_object(Bucket='b', Key=archive_publish.EXPLORER_STAGED_POINTER, Body=b'{bad json')
    elif mode == 'missing_bundle':
        del store.objects[bundle_key]
    elif mode == 'bundle_size_mismatch':
        pointer['bundle_size'] += 1
        store.put_object(Bucket='b', Key=archive_publish.EXPLORER_STAGED_POINTER, Body=json.dumps(pointer).encode())
    elif mode == 'bundle_sha_mismatch':
        raw_bundle = store.objects[bundle_key][0]
        flipped = bytes([raw_bundle[0] ^ 1]) + raw_bundle[1:]
        store.put_object(Bucket='b', Key=bundle_key, Body=flipped, ContentType='application/gzip')
    elif mode == 'selector_sha_mismatch':
        pointer['selector_sha256'] = '0' * 64
        store.put_object(Bucket='b', Key=archive_publish.EXPLORER_STAGED_POINTER, Body=json.dumps(pointer).encode())

    with pytest.raises(ValueError):
        archive_publish.promote_staged_explorer_pointer(store, bucket='b', release_id=rid)
    assert store.objects[archive_publish.EXPLORER_LIVE_POINTER][0] == existing_live
    assert archive_publish.EXPLORER_STAGED_POINTER in store.objects


def test_publish_explorer_enrichments_write_staged_pointer(tmp_path, monkeypatch):
    script = ROOT / 'scripts/publication/publish-explorer-enrichments.py'
    spec = importlib.util.spec_from_file_location('publish_explorer_enrichments', script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rid = 'a' * 64
    base_root = '2' * 64
    obj_raw = b'{"ok":true}'
    obj_sha = sha256(obj_raw).hexdigest()
    selector_obj = {
        'scope': 'archive',
        'release_id': rid,
        'root': {'sha256': obj_sha, 'path': f'objects/{obj_sha}.json', 'size': len(obj_raw)},
    }
    selector_raw = json.dumps(selector_obj, sort_keys=True, separators=(',', ':')).encode('utf-8')
    objects_dir = tmp_path / 'objects'
    objects_dir.mkdir()
    (objects_dir / f'{obj_sha}.json').write_bytes(obj_raw)
    (tmp_path / 'selector.json').write_bytes(selector_raw)
    (tmp_path / 'receipt.json').write_text(json.dumps({
        'baseRoot': base_root,
        'root': obj_sha,
        'release': rid,
        'stagedObjects': 1,
    }))

    store = ExplorerStore()
    index_sha = '1' * 64
    bundle_bytes = b'explorer-bundle-tar-gz'
    bundle_sha = sha256(bundle_bytes).hexdigest()
    bundle_key = archive_publish.explorer_bundle_key(rid, index_sha)
    store.put_object(Bucket='congressional-tech-raw', Key=bundle_key, Body=bundle_bytes, ContentType='application/gzip')

    def fake_public(url):
        if url.endswith('/manifest.json'):
            return json.dumps({'release_id': rid}).encode('utf-8')
        if url.endswith('/selector.json'):
            return json.dumps({'release_id': rid, 'root': {'sha256': base_root}}).encode('utf-8')
        key = 'viewer-publications/' + url.split('/viewer-publications/', 1)[1]
        data, meta = store.objects[key]
        return gzip.decompress(data) if meta.get('ContentEncoding') == 'gzip' else data

    monkeypatch.setattr(mod, 'public_bytes', fake_public)
    monkeypatch.setattr(mod.boto3, 'client', lambda *a, **k: store)

    res = mod.run(
        tmp_path,
        'https://r2.example.test',
        'congressional-tech-raw',
        2,
        write_staged_pointer=True,
        browse_index_sha256=index_sha,
        browse_bundle_sha256=bundle_sha,
        browse_bundle_size=len(bundle_bytes),
    )
    assert res['stagedPointer'] == archive_publish.EXPLORER_STAGED_POINTER
    raw, meta = store.objects[archive_publish.EXPLORER_STAGED_POINTER]
    assert meta['CacheControl'] == 'no-store'
    staged = json.loads(raw)
    assert staged['release_id'] == rid and staged['selector_sha256'] == sha256(selector_raw).hexdigest()

    # Now promote via archive_publish and confirm end-to-end compatibility!
    promoted = archive_publish.promote_staged_explorer_pointer(store, bucket='congressional-tech-raw', release_id=rid)
    assert promoted['status'] == 'promoted' and promoted['record_root'] == obj_sha
    assert archive_publish.EXPLORER_LIVE_POINTER in store.objects
    assert archive_publish.EXPLORER_STAGED_POINTER not in store.objects

    # Mismatched bundle size or SHA-256 fails closed before writing explorer-staged.json.
    with pytest.raises(ValueError, match='size mismatch'):
        mod.run(
            tmp_path,
            'https://r2.example.test',
            'congressional-tech-raw',
            2,
            write_staged_pointer=True,
            browse_index_sha256=index_sha,
            browse_bundle_sha256=bundle_sha,
            browse_bundle_size=len(bundle_bytes) + 10,
        )
    assert archive_publish.EXPLORER_STAGED_POINTER not in store.objects

    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        mod.run(
            tmp_path,
            'https://r2.example.test',
            'congressional-tech-raw',
            2,
            write_staged_pointer=True,
            browse_index_sha256=index_sha,
            browse_bundle_sha256='0' * 64,
            browse_bundle_size=len(bundle_bytes),
        )
    assert archive_publish.EXPLORER_STAGED_POINTER not in store.objects


def test_commit_remote_staged_promotes_explorer_live_pointer_and_fails_closed_when_corrupt(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT / 'packages/viewer_publication/tests'))
    from test_archive_publish import Native, candidate, encoded, launch, record
    from test_archive_publish_job import publish_spec
    from test_spicyengine_sync_1c2 import SyncStore, _candidate_with_detail, _stage_body_text_export
    from viewer_publication import archive_publish_job, body_text_export, body_text_publish

    monkeypatch.setattr(archive_publish, 'require_release_gates', lambda *a, **k: None)

    class CombinedStore(SyncStore):
        def __init__(self):
            super().__init__()
            self.encodings: dict[str, str] = {}

        def put_object(self, **request):
            enc = request.pop('ContentEncoding', None)
            res = super().put_object(**request)
            if enc:
                self.encodings[request['Key']] = enc
            return res

        def get_object(self, *, Bucket, Key):
            resp = super().get_object(Bucket=Bucket, Key=Key)
            if Key in self.encodings:
                resp['ContentEncoding'] = self.encodings[Key]
            return resp

        def head_object(self, *, Bucket, Key):
            if Key not in self.objects:
                raise ClientError({'Error': {'Code': '404'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
            data = self.objects[Key]
            return {'ContentLength': len(data), 'ETag': f'"{md5(data).hexdigest()}"'}

        def get_paginator(self, name):
            store = self

            class Paginator:
                def paginate(self, *, Bucket, Prefix=''):
                    yield {'Contents': [
                        {'Key': k, 'Size': len(store.objects[k]), 'ETag': f'"{md5(store.objects[k]).hexdigest()}"'}
                        for k in sorted(store.objects) if k.startswith(Prefix)
                    ]}

            return Paginator()

    store = CombinedStore()
    native = Native(store)
    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'd1').hexdigest(), md5=md5(b'd1').hexdigest(), size=2, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=first_manifest['release_id'],
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    pointer, etag = archive_publish.read_pointer(store, bucket='derived-fixture')
    input_record, keys = record()
    passed = lambda **ctx: dict(status='passed', releaseId=ctx['release_id'], targets='owner-approved')
    archive_publish.publish_candidate(
        client=store, engine=native, bucket='derived-fixture', work=second_dir / 'publish',
        **second_artifacts, input_record=input_record, receipt_keys=keys,
        pointer=pointer, expected_etag=etag, public_origin='https://archive.example.test',
        canary=passed, contract=passed, base_release=second_dir / 'base-release',
        stage_only=True,
    )
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_new,
                            detail_entry=second_manifest['files'][0], payload=b'PAR1-bt-2-PAR1', live=False)
    _seed_explorer_stage(store, release_id=r_new, gzip_selector=True)

    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    res = archive_publish_job.commit_remote_staged(
        spec, expected_release_id=r_new, storage_factory=lambda **_: store,
        spicyengine_sync_mode='async',
    )
    assert res['status'] == 'published'
    assert res['explorer']['status'] == 'promoted'
    assert res['explorer']['release_id'] == r_new
    live_text = json.loads(store.objects['derived/body_text/current.json'])
    assert live_text['release_id'] == r_new
    assert live_text['contact_policy_sha256'] == body_text_export.POLICY_SHA256
    assert archive_publish.EXPLORER_LIVE_POINTER in store.objects
    assert archive_publish.EXPLORER_STAGED_POINTER not in store.objects
    assert body_text_publish.STAGED_POINTER_KEY not in store.objects
    assert archive_publish.STAGED_POINTER not in store.objects


@pytest.mark.parametrize('commit_kind', ['commit_remote_staged', 'commit_staged'])
@pytest.mark.parametrize('corrupt_mode', ['corrupt_json', 'selector_sha_mismatch'])
def test_corrupt_explorer_staged_pointer_blocks_manifest_and_body_text_flip(
    tmp_path, monkeypatch, commit_kind, corrupt_mode,
):
    import sys
    sys.path.insert(0, str(ROOT / 'packages/viewer_publication/tests'))
    from test_archive_publish import Native, candidate, launch, record
    from test_archive_publish_job import publish_spec
    from test_spicyengine_sync_1c2 import SyncStore, _candidate_with_detail, _stage_body_text_export
    from viewer_publication import archive_publish_job, body_text_publish

    monkeypatch.setattr(archive_publish, 'require_release_gates', lambda *a, **k: None)

    class CombinedStore(SyncStore):
        def __init__(self):
            super().__init__()
            self.encodings: dict[str, str] = {}

        def put_object(self, **request):
            enc = request.pop('ContentEncoding', None)
            res = super().put_object(**request)
            if enc:
                self.encodings[request['Key']] = enc
            return res

        def get_object(self, *, Bucket, Key):
            resp = super().get_object(Bucket=Bucket, Key=Key)
            if Key in self.encodings:
                resp['ContentEncoding'] = self.encodings[Key]
            return resp

        def head_object(self, *, Bucket, Key):
            if Key not in self.objects:
                raise ClientError({'Error': {'Code': '404'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
            data = self.objects[Key]
            return {'ContentLength': len(data), 'ETag': f'"{md5(data).hexdigest()}"'}

    store = CombinedStore()
    native = Native(store)
    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'd1').hexdigest(), md5=md5(b'd1').hexdigest(), size=2, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    pointer, etag = archive_publish.read_pointer(store, bucket='derived-fixture')
    input_record, keys = record()
    passed = lambda **ctx: dict(status='passed', releaseId=ctx['release_id'], targets='owner-approved')
    staged_res = archive_publish.publish_candidate(
        client=store, engine=native, bucket='derived-fixture', work=second_dir / 'publish',
        **second_artifacts, input_record=input_record, receipt_keys=keys,
        pointer=pointer, expected_etag=etag, public_origin='https://archive.example.test',
        canary=passed, contract=passed, base_release=second_dir / 'base-release',
        stage_only=True,
    )
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_new,
                            detail_entry=second_manifest['files'][0], payload=b'PAR1-bt-2-PAR1', live=False)
    bad_pointer, _, _ = _seed_explorer_stage(store, release_id=r_new, gzip_selector=True)
    if corrupt_mode == 'corrupt_json':
        store.put_object(Bucket='derived-fixture', Key=archive_publish.EXPLORER_STAGED_POINTER, Body=b'{bad json')
    else:
        bad_pointer['selector_sha256'] = '0' * 64
        store.put_object(
            Bucket='derived-fixture', Key=archive_publish.EXPLORER_STAGED_POINTER,
            Body=json.dumps(bad_pointer).encode('utf-8'),
        )

    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    before_events = len(store.events)

    if commit_kind == 'commit_remote_staged':
        with pytest.raises(ValueError):
            archive_publish_job.commit_remote_staged(
                spec, expected_release_id=r_new, storage_factory=lambda **_: store,
                spicyengine_sync_mode='async',
            )
    else:
        work_dir = Path(spec['work'])
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
            status='staged', bucket='derived-fixture', **staged_res['staged'],
        )))
        with pytest.raises(ValueError):
            archive_publish_job.commit_staged(
                spec, storage_factory=lambda **_: store, spicyengine_sync_mode='async',
            )

    # Live manifest, live body_text, and explorer-live must NOT flip when explorer-staged.json is invalid!
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_old
    assert json.loads(store.objects['derived/body_text/current.json'])['release_id'] == r_old
    assert archive_publish.EXPLORER_LIVE_POINTER not in store.objects
    assert archive_publish.EXPLORER_STAGED_POINTER in store.objects
    assert body_text_publish.STAGED_POINTER_KEY in store.objects
    assert archive_publish.STAGED_POINTER in store.objects
    assert not any(
        ev in {
            ('put', 'viewer-publications/manifest.json'),
            ('put', 'derived/body_text/current.json'),
            ('put', archive_publish.EXPLORER_LIVE_POINTER),
        }
        for ev in store.events[before_events:]
    )


def test_seed_explorer_live_pointer_verifies_artifacts_and_guards_overwrite():
    store = ExplorerStore()
    release_id = 'a' * 64
    staged, bundle_key, selector_key = _seed_explorer_stage(store, release_id=release_id, gzip_selector=True)
    pointer = {k: v for k, v in staged.items() if k != 'staged_at'}

    # First seed succeeds and writes Cache-Control: no-store.
    res = archive_publish.seed_explorer_live_pointer(store, bucket='b', pointer=pointer)
    assert res['status'] == 'seeded'
    assert res['pointer_key'] == archive_publish.EXPLORER_LIVE_POINTER
    raw, meta = store.objects[archive_publish.EXPLORER_LIVE_POINTER]
    assert meta['CacheControl'] == 'no-store'
    assert store.put_conditions[archive_publish.EXPLORER_LIVE_POINTER] == {'IfNoneMatch': '*'}
    assert json.loads(raw)['release_id'] == release_id
    assert 'promoted_at' in json.loads(raw)

    # Default overwrite=False refuses to clobber an existing live pointer (412 PreconditionFailed).
    with pytest.raises(ClientError):
        archive_publish.seed_explorer_live_pointer(store, bucket='b', pointer=pointer)

    # Explicit overwrite=True replaces the live pointer through the CLI helper too.
    spec = importlib.util.spec_from_file_location(
        'publish_explorer_enrichments', ROOT / 'scripts/publication/publish-explorer-enrichments.py',
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cli_res = mod.seed_live_pointer(
        'https://r2.example.test', 'b', 4,
        release_id=pointer['release_id'],
        index_sha256=pointer['index_sha256'],
        bundle_sha256=pointer['bundle_sha256'],
        bundle_size=pointer['bundle_size'],
        record_pool=pointer['record_pool'],
        record_root=pointer['record_root'],
        selector_sha256=pointer['selector_sha256'],
        overwrite=True,
        client=store,
    )
    assert cli_res['status'] == 'seeded'
    assert store.put_conditions[archive_publish.EXPLORER_LIVE_POINTER] == {}

    # Bad bundle or selector SHA fails closed before touching the live pointer.
    with pytest.raises(ValueError, match='bundle SHA-256 mismatch'):
        archive_publish.seed_explorer_live_pointer(
            store, bucket='b', pointer=dict(pointer, bundle_sha256='f' * 64), overwrite=True,
        )
    with pytest.raises(ValueError, match='selector SHA-256 mismatch'):
        archive_publish.seed_explorer_live_pointer(
            store, bucket='b', pointer=dict(pointer, selector_sha256='f' * 64), overwrite=True,
        )
    assert bundle_key in store.objects and selector_key in store.objects


def test_seed_live_pointer_default_client_disables_sdk_mutation_retries(monkeypatch):
    from types import SimpleNamespace

    store = ExplorerStore()
    release_id = 'b' * 64
    staged, _, _ = _seed_explorer_stage(store, release_id=release_id, gzip_selector=True)
    pointer = {k: v for k, v in staged.items() if k != 'staged_at'}
    spec = importlib.util.spec_from_file_location(
        'publish_explorer_enrichments', ROOT / 'scripts/publication/publish-explorer-enrichments.py',
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    captured = {}

    def fake_client(service, **kwargs):
        captured['service'] = service
        captured['config'] = kwargs['config']
        store.meta = SimpleNamespace(config=kwargs['config'])
        return store

    monkeypatch.setattr(mod.boto3, 'client', fake_client)
    res = mod.seed_live_pointer(
        'https://r2.example.test', 'b', 4,
        release_id=pointer['release_id'],
        index_sha256=pointer['index_sha256'],
        bundle_sha256=pointer['bundle_sha256'],
        bundle_size=pointer['bundle_size'],
        record_pool=pointer['record_pool'],
        record_root=pointer['record_root'],
        selector_sha256=pointer['selector_sha256'],
    )
    assert res['status'] == 'seeded'
    assert captured['service'] == 's3'
    assert captured['config'].retries == {'total_max_attempts': 1}

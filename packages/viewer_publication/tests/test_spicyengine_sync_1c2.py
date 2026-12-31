"""1C-2 synchronization tests: body_text + SpicyEngine sync gated ahead of manifest flips."""
from __future__ import annotations

from hashlib import md5, sha256
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from test_archive_publish import Native, StorageError, Store, candidate, encoded, launch, record
from test_archive_publish_job import publish_spec
from viewer_publication import archive_publish, archive_publish_job, body_text_export, body_text_publish
from viewer_publication.archive_format import release_identity


@pytest.fixture(autouse=True)
def stub_release_gates(monkeypatch):
    calls = []
    monkeypatch.setattr(archive_publish, 'require_release_gates', lambda *a, **k: calls.append((a, k)))
    return calls


def _candidate_with_detail(root: Path, *, list_bytes: bytes, detail_bytes: bytes):
    out = root / 'release'
    out.mkdir(parents=True)
    (out / 'list.parquet').write_bytes(list_bytes)
    (out / 'detail.parquet').write_bytes(detail_bytes)
    files = [
        dict(name='detail.parquet', sha256=sha256(detail_bytes).hexdigest(),
             md5=md5(detail_bytes).hexdigest(), size=len(detail_bytes), rows=1),
        dict(name='list.parquet', sha256=sha256(list_bytes).hexdigest(),
             md5=md5(list_bytes).hexdigest(), size=len(list_bytes), rows=1),
    ]
    rid = release_identity(1, files)
    manifest = dict(schema_version=1, files=files, facet_counts=[], release_id=rid)
    manifest_path = out / 'manifest.json'
    manifest_path.write_bytes(encoded(manifest))
    res_path = root / 'result.json'
    res_path.write_bytes(encoded(dict(outputs=files, queries=[
        dict(name=q, data=[dict(violation=0)])
        for q in ['invariants', 'model_invariants', 'url_state_invariants', 'profile_completeness']
    ])))
    artifacts = dict(
        release=out,
        manifest_pin=dict(path=str(manifest_path), sha256=sha256(manifest_path.read_bytes()).hexdigest(),
                          size=manifest_path.stat().st_size),
        result_pin=dict(path=str(res_path), sha256=sha256(res_path.read_bytes()).hexdigest(),
                        size=res_path.stat().st_size),
    )
    return artifacts, manifest


class SyncStore(Store):
    """In-memory R2 store supporting paged listings and deletes for staged promotion."""

    def __init__(self):
        super().__init__()
        self.clock = 0
        self.modified = {}

    def put_object(self, **request):
        res = super().put_object(**request)
        self.clock += 1
        self.modified[request['Key']] = self.clock
        return res

    def get_object(self, *, Bucket, Key):
        resp = super().get_object(Bucket=Bucket, Key=Key)
        resp['LastModified'] = self.modified.get(Key, 0)
        return resp

    def list_objects_v2(self, *, Bucket, Prefix='', **kwargs):
        return dict(
            Contents=[
                dict(Key=key, LastModified=self.modified.get(key, 0), Size=len(self.objects[key]))
                for key in sorted(self.objects)
                if key.startswith(Prefix)
            ],
            IsTruncated=False,
        )

    def delete_object(self, *, Bucket, Key):
        self.events.append(('delete', Key))
        if Key not in self.objects:
            raise StorageError(404)
        del self.objects[Key]


def _stage_body_text_export(store: SyncStore, *, bucket: str, release_id: str, detail_entry: dict,
                            payload: bytes, live: bool = False) -> dict:
    digest = sha256(payload).hexdigest()
    key = f'derived/body_text/{digest}.parquet'
    store.objects[key] = payload
    store.clock += 1
    store.modified[key] = store.clock
    pointer = dict(
        version=1,
        contact_policy_sha256=body_text_export.POLICY_SHA256,
        key=key,
        sha256=digest,
        bytes=len(payload),
        rows=1,
        release_id=release_id,
        detail={'sha256': detail_entry['sha256'], 'size': detail_entry['size']},
    )
    ptr_key = 'derived/body_text/current.json' if live else body_text_publish.STAGED_POINTER_KEY
    store.put_object(
        Bucket=bucket,
        Key=ptr_key,
        Body=encoded(pointer),
        ContentLength=len(encoded(pointer)),
        ContentType='application/json',
        CacheControl='no-store',
    )
    return pointer


@pytest.mark.parametrize('policy', [None, '0' * 64], ids=['missing', 'stale'])
def test_staged_body_text_requires_current_contact_policy(policy):
    store = SyncStore()
    detail = dict(sha256='a' * 64, size=8)
    release_id = 'b' * 64
    _stage_body_text_export(store, bucket='derived-fixture', release_id='c' * 64,
                            detail_entry=detail, payload=b'old', live=True)
    staged = _stage_body_text_export(store, bucket='derived-fixture', release_id=release_id,
                                     detail_entry=detail, payload=b'new')
    if policy is None:
        del staged['contact_policy_sha256']
    else:
        staged['contact_policy_sha256'] = policy
    store.objects[body_text_publish.STAGED_POINTER_KEY] = encoded(staged)
    before = store.objects.copy()
    with pytest.raises(ValueError, match='Missing or stale body_text contact policy'):
        body_text_publish.promote_staged_body_text(
            store, bucket='derived-fixture', release_id=release_id, detail_entry=detail)
    assert store.objects == before


def test_stage_sync_commit_orders_body_text_and_spicyengine_before_manifest_flip(tmp_path):
    store = SyncStore()
    native = Native(store)

    # Publish initial release r_old.
    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one-list')
    r_old = first_manifest['release_id']
    first_res, _, _ = launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    assert first_res['status'] == 'published'
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    # Build second candidate r_new with a real detail.parquet entry.
    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two-list', detail_bytes=b'detail-two-bytes',
    )
    r_new = second_manifest['release_id']
    files = second_manifest['files']

    pointer, etag = archive_publish.read_pointer(store, bucket='derived-fixture')
    input_record, keys = record()
    passed = lambda **ctx: dict(status='passed', releaseId=ctx['release_id'], targets='owner-approved')

    # Stage r_new without flipping live manifest.json.
    staged_res = archive_publish.publish_candidate(
        client=store, engine=native, bucket='derived-fixture', work=second_dir / 'publish',
        **second_artifacts, input_record=input_record, receipt_keys=keys,
        pointer=pointer, expected_etag=etag, public_origin='https://archive.example.test',
        canary=passed, contract=passed, base_release=second_dir / 'base-release',
        stage_only=True,
    )
    assert staged_res['status'] == 'staged'
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_old
    assert json.loads(store.objects[archive_publish.STAGED_POINTER])['release_id'] == r_new

    # Write staged-publication.json and publish spec for commit_staged().
    job_dir = tmp_path / 'job'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    work_dir = Path(spec['work'])
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
        status='staged', bucket='derived-fixture', **staged_res['staged'],
    )))

    # Stage body_text export for r_new (still leaves live pointers on r_old!).
    bt_new_ptr = _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=files[0],
        payload=b'PAR1-bt-2-PAR1', live=False,
    )
    assert json.loads(store.objects['derived/body_text/current.json'])['release_id'] == r_old

    # Simulate SpicyEngine warming up after trigger and switching to r_new before flip!
    timeline = []
    engine_state = {'release_id': r_old, 'polls': 0}

    def fake_trigger(rid):
        timeline.append(('trigger', rid))
        # While SpicyEngine is indexing, live manifest is STILL r_old!
        assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_old

    def fake_health(url, timeout):
        engine_state['polls'] += 1
        timeline.append(('health', engine_state['polls']))
        if engine_state['polls'] >= 3:
            engine_state['release_id'] = r_new
        return {'release_id': engine_state['release_id'], 'serenedb': {'connected': True}}

    now = [0.0]
    committed = archive_publish_job.commit_staged(
        spec,
        storage_factory=lambda **_: store,
        spicyengine_origin='https://spicyengine.example.test',
        spicyengine_sync_mode='blocking',
        spicyengine_timeout=30.0,
        health_fetcher=fake_health,
        sync_trigger=fake_trigger,
        clock=lambda: now[0],
        sleep=lambda dt: now.__setitem__(0, now[0] + dt),
    )
    assert committed['status'] == 'published'
    assert committed['live_release'] == r_new
    assert committed['body_text']['status'] == 'promoted'
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_new
    assert json.loads(store.objects['derived/body_text/current.json']) == bt_new_ptr
    assert archive_publish.STAGED_POINTER not in store.objects
    assert body_text_publish.STAGED_POINTER_KEY not in store.objects
    # Old body_text parquet retired after promotion; new parquet retained.
    assert bt_new_ptr['key'] in store.objects
    assert not any(k.endswith(f"{sha256(b'PAR1-bt-1-PAR1').hexdigest()}.parquet") for k in store.objects)
    # Trigger ran before the live manifest flip.
    assert timeline[0] == ('health', 1)
    assert timeline[1] == ('trigger', r_new)
    assert engine_state['release_id'] == r_new


@pytest.mark.parametrize('failure_mode', ['missing_body_text', 'mismatched_body_text', 'spicyengine_stale', 'spicyengine_disconnected'])
def test_failure_or_mismatch_blocks_flip_and_keeps_live_pointers_intact(tmp_path, failure_mode):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    second_detail = second_manifest['files'][0]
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

    job_dir = tmp_path / 'job'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    work_dir = Path(spec['work'])
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
        status='staged', bucket='derived-fixture', **staged_res['staged'],
    )))

    if failure_mode == 'mismatched_body_text':
        _stage_body_text_export(
            store, bucket='derived-fixture', release_id='f' * 64,
            detail_entry=second_detail, payload=b'PAR1-bt-wrong-PAR1', live=False,
        )
    elif failure_mode in ('spicyengine_stale', 'spicyengine_disconnected'):
        _stage_body_text_export(
            store, bucket='derived-fixture', release_id=r_new,
            detail_entry=second_detail, payload=b'PAR1-bt-2-PAR1', live=False,
        )

    now = [0.0]
    def health(url, timeout):
        if failure_mode == 'spicyengine_disconnected':
            return {'release_id': r_new, 'serenedb': {'connected': False}}
        return {'release_id': r_old, 'serenedb': {'connected': True}}

    # Note candidate() has no detail.parquet; inject detail_entry check only when present.
    before_events = len(store.events)
    with pytest.raises((ValueError, RuntimeError)):
        archive_publish_job.commit_staged(
            spec,
            storage_factory=lambda **_: store,
            spicyengine_origin='https://spicyengine.example.test',
            spicyengine_sync_mode='blocking',
            spicyengine_timeout=10.0,
            health_fetcher=health,
            clock=lambda: now[0],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
        )

    # Zero manifest or body_text pointer flips occurred!
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_old
    assert json.loads(store.objects['derived/body_text/current.json'])['release_id'] == r_old
    assert not any(
        ev == ('put', 'viewer-publications/manifest.json') or ev == ('put', 'derived/body_text/current.json')
        for ev in store.events[before_events:]
    )


def test_archive_workflow_and_spicyengine_timer_align_pre_flip_sync():
    root = Path(__file__).resolve().parents[3]
    wf = yaml.load((root / '.github/workflows/archive-jobs.yml').read_text(), Loader=yaml.BaseLoader)
    steps = wf['jobs']['publish']['steps']
    pub_idx = next(i for i, s in enumerate(steps) if s.get('run', '').endswith('run-archive-job.py publish --keep-candidate'))
    bt_idx = next(i for i, s in enumerate(steps) if 'viewer_publication.body_text_publish' in s.get('run', ''))
    commit_idx = next(i for i, s in enumerate(steps) if '--commit-staged' in s.get('run', ''))
    mcp_idx = next(i for i, s in enumerate(steps) if s.get('name') == 'Confirm the hosted MCP serves the selected release')
    assert pub_idx < bt_idx < commit_idx < mcp_idx
    assert steps[pub_idx]['env']['ARCHIVE_STAGE_ONLY'] == 'true'
    assert '--prefer-staged' in steps[bt_idx]['run'] and '--stage-only' in steps[bt_idx]['run']
    assert 'SPICYENGINE_ORIGIN' in steps[commit_idx]['env']
    assert steps[commit_idx]['env']['SPICYENGINE_SYNC_MODE'] == "${{ vars.SPICYENGINE_SYNC_MODE || 'async' }}"
    assert '45.55.61.191' not in (root / '.github/workflows/archive-jobs.yml').read_text()

    timer = (root / 'deploy/spicyengine/spicyengine-update.timer').read_text()
    assert 'OnCalendar=*:*:00' in timer
    update_sh = (root / 'deploy/spicyengine/update.sh').read_text()
    assert '--prefer-staged' in update_sh


def test_search_installer_rejects_wrong_reader_bytes_before_switching(tmp_path):
    import runpy
    import tomllib

    root = Path(__file__).resolve().parents[3]
    directory = root / 'deploy/spicyengine'
    code = runpy.run_path(str(directory / 'install-citation-reader.py'))
    lock = (root / 'uv.lock').read_text()
    (tmp_path / 'uv.lock').write_text(lock)
    reader, = (p for p in tomllib.loads(lock)['package'] if p['name'] == 'spicy-docs-citations')
    archive = tmp_path / reader['source']['path']
    archive.parent.mkdir()
    archive.write_bytes(b'unverified wheel bytes')
    with pytest.raises(ValueError, match='does not match the locked SHA-256'):
        code['install'](tmp_path)

    install = (directory / 'install.sh').read_text()
    assert install.index('install-citation-reader.py') < install.index('congress-current.next')
    assert 'SPICYENGINE_CITED_AUTHORITIES=false' in (directory / 'search.env').read_text()
    assert 'set -- --cited-authorities "$@"' in (directory / 'update.sh').read_text()


def test_commit_remote_staged_flips_manifest_and_body_text_after_spicyengine_sync(tmp_path):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    second_detail = second_manifest['files'][0]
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
    bt_new_ptr = _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_detail,
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    # Fresh runner without staged-publication.json commits directly from R2 staged pointers.
    job_dir = tmp_path / 'fresh-runner'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}

    committed = archive_publish_job.commit_remote_staged(
        spec,
        expected_release_id=r_new,
        storage_factory=lambda **_: store,
        spicyengine_origin='https://spicyengine.example.test',
        spicyengine_sync_mode='blocking',
        spicyengine_timeout=10.0,
        health_fetcher=lambda url, timeout: {'release_id': r_new, 'serenedb': {'connected': True}},
    )
    assert committed['status'] == 'published'
    assert committed['live_release'] == r_new
    assert committed['body_text']['status'] == 'promoted'
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_new
    assert json.loads(store.objects['derived/body_text/current.json']) == bt_new_ptr
    assert archive_publish.STAGED_POINTER not in store.objects
    assert body_text_publish.STAGED_POINTER_KEY not in store.objects


@pytest.mark.parametrize('failure_mode', ['missing_staged', 'wrong_expected_id', 'live_drifted', 'spicyengine_stale'])
def test_commit_remote_staged_fails_closed_without_flipping(tmp_path, failure_mode):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    second_detail = second_manifest['files'][0]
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
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_detail,
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    if failure_mode == 'missing_staged':
        store.objects.pop(archive_publish.STAGED_POINTER, None)
    elif failure_mode == 'live_drifted':
        drifted = json.loads(store.objects['viewer-publications/manifest.json'])
        drifted['release_id'] = 'a' * 64
        store.objects['viewer-publications/manifest.json'] = json.dumps(drifted).encode()

    job_dir = tmp_path / 'fresh-runner'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    now = [0.0]

    with pytest.raises((ValueError, RuntimeError)):
        archive_publish_job.commit_remote_staged(
            spec,
            expected_release_id=('b' * 64) if failure_mode == 'wrong_expected_id' else r_new,
            storage_factory=lambda **_: store,
            spicyengine_origin='https://spicyengine.example.test',
            spicyengine_sync_mode='blocking',
            spicyengine_timeout=5.0,
            health_fetcher=lambda url, timeout: {
                'release_id': r_old if failure_mode == 'spicyengine_stale' else r_new,
                'serenedb': {'connected': True},
            },
            clock=lambda: now[0],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
        )
    assert json.loads(store.objects['derived/body_text/current.json'])['release_id'] == r_old
    if failure_mode != 'live_drifted':
        assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_old


def test_commit_remote_staged_recovers_after_body_text_promotion_failure_and_lost_ack(tmp_path, monkeypatch):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    second_detail = second_manifest['files'][0]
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
    bt_new_ptr = _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_detail,
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    job_dir = tmp_path / 'fresh-runner'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}

    # 1. Simulate lost ACK on manifest flip + transient body_text promotion failure.
    orig_put = store.put_object
    lost_ack = {'done': False}
    def flaky_put(**kwargs):
        resp = orig_put(**kwargs)
        if kwargs.get('Key') == 'viewer-publications/manifest.json' and not lost_ack['done']:
            lost_ack['done'] = True
            raise RuntimeError('simulated lost ack after server write')
        return resp
    monkeypatch.setattr(store, 'put_object', flaky_put)

    orig_promote = body_text_publish.promote_staged_body_text
    monkeypatch.setattr(
        body_text_publish, 'promote_staged_body_text',
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('transient promote failure')),
    )

    with pytest.raises(RuntimeError, match='transient promote failure'):
        archive_publish_job.commit_remote_staged(
            spec,
            expected_release_id=r_new,
            storage_factory=lambda **_: store,
            spicyengine_origin='https://spicyengine.example.test',
            spicyengine_sync_mode='blocking',
            spicyengine_timeout=10.0,
            health_fetcher=lambda url, timeout: {'release_id': r_new, 'serenedb': {'connected': True}},
        )

    # Manifest flip was reconciled, staged.json is STILL retained for recovery, status is NOT 'published'!
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_new
    assert archive_publish.STAGED_POINTER in store.objects
    failed_status = json.loads(store.objects['viewer-publications/status.json'])
    assert failed_status['status'] == 'failed'
    assert failed_status['live_release'] == r_new
    assert failed_status['live_release_basis'] == 'selected_pointer_reconciled'

    # 2. Retry succeeds via already_published recovery: promotes body_text, clears staged.json, updates status.json!
    monkeypatch.setattr(body_text_publish, 'promote_staged_body_text', orig_promote)
    recovered = archive_publish_job.commit_remote_staged(
        spec,
        expected_release_id=r_new,
        storage_factory=lambda **_: store,
        spicyengine_origin='https://spicyengine.example.test',
        spicyengine_sync_mode='blocking',
        spicyengine_timeout=10.0,
        health_fetcher=lambda url, timeout: {'release_id': r_new, 'serenedb': {'connected': True}},
    )
    assert recovered['status'] == 'already_published'
    assert recovered['body_text']['status'] == 'promoted'
    assert json.loads(store.objects['derived/body_text/current.json']) == bt_new_ptr
    assert archive_publish.STAGED_POINTER not in store.objects
    final_status = json.loads(store.objects['viewer-publications/status.json'])
    assert final_status['status'] == 'published'
    assert final_status['live_release'] == r_new


def test_commit_remote_staged_validates_origin_detail_pin_manifest_and_cli(tmp_path):
    import subprocess
    import sys

    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)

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

    job_dir = tmp_path / 'fresh-runner'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}

    # Missing spicyengine_origin fails closed in blocking mode unless allow_missing_spicyengine_origin=True.
    with pytest.raises(ValueError, match='SpicyEngine origin is required'):
        archive_publish_job.commit_remote_staged(
            spec, expected_release_id=r_new, storage_factory=lambda **_: store,
            spicyengine_sync_mode='blocking',
        )

    # Non-64-hex / empty expected_release_id fails closed.
    with pytest.raises(ValueError):
        archive_publish_job.commit_remote_staged(
            spec, expected_release_id='', storage_factory=lambda **_: store,
            spicyengine_origin='https://spicyengine.example.test',
        )

    # Malformed staged['detail'] (non-dict or bool size) fails closed.
    staged_obj = json.loads(store.objects[archive_publish.STAGED_POINTER])
    store.objects[archive_publish.STAGED_POINTER] = json.dumps({**staged_obj, 'detail': 'corrupt'}).encode()
    with pytest.raises(ValueError, match='invalid shape'):
        archive_publish_job.commit_remote_staged(
            spec, expected_release_id=r_new, storage_factory=lambda **_: store,
            spicyengine_origin='https://spicyengine.example.test',
        )

    # CLI validation on run-archive-job.py rejects incompatible flags and empty --expected-release-id.
    root = Path(__file__).resolve().parents[3]
    runner = root / '.github/scripts/run-archive-job.py'
    for bad_args in (
        ['publish', '--commit-remote-staged', '--keep-candidate'],
        ['publish', '--commit-staged', '--nightly-work', str(tmp_path)],
        ['publish', '--expected-release-id', r_new],
    ):
        proc = subprocess.run([sys.executable, '-I', str(runner), *bad_args], capture_output=True, text=True)
        assert proc.returncode == 2, (bad_args, proc.stderr)


@pytest.mark.parametrize('entry', ['commit_staged', 'commit_remote_staged'])
def test_async_spicyengine_sync_mode_flips_pointers_even_on_503(tmp_path, monkeypatch, capsys, entry):
    from urllib.error import HTTPError

    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    first_detail = dict(name='detail.parquet', sha256=sha256(b'detail-1').hexdigest(),
                        md5=md5(b'detail-1').hexdigest(), size=8, rows=1)
    _stage_body_text_export(store, bucket='derived-fixture', release_id=r_old,
                            detail_entry=first_detail, payload=b'PAR1-bt-1-PAR1', live=True)

    second_dir = tmp_path / 'second'
    second_artifacts, second_manifest = _candidate_with_detail(
        second_dir, list_bytes=b'release-two', detail_bytes=b'detail-two',
    )
    r_new = second_manifest['release_id']
    second_detail = second_manifest['files'][0]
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
    bt_new_ptr = _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_detail,
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    job_dir = tmp_path / 'job'
    job_dir.mkdir(parents=True, exist_ok=True)
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    if entry == 'commit_staged':
        work_dir = Path(spec['work'])
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
            status='staged', bucket='derived-fixture', **staged_res['staged'],
        )))

    summary = tmp_path / 'trigger-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    monkeypatch.delenv('SPICYENGINE_SYNC_MODE', raising=False)
    monkeypatch.delenv('SPICYENGINE_SYNC_DISABLED', raising=False)
    trigger_calls = []

    def failing_trigger(rid):
        # Archive and body_text pointers are already live BEFORE async sync runs.
        assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_new
        assert json.loads(store.objects['derived/body_text/current.json']) == bt_new_ptr
        trigger_calls.append(rid)
        raise HTTPError('https://spicyengine.example.test/sync', 503, 'Service Unavailable', {}, None)

    def never_health(*args, **kwargs):
        raise AssertionError('async mode must not block on /v1/health')

    fn = getattr(archive_publish_job, entry)
    extra = {'expected_release_id': r_new} if entry == 'commit_remote_staged' else {}
    res = fn(
        spec,
        storage_factory=lambda **_: store,
        spicyengine_origin=None,
        health_fetcher=never_health,
        sync_trigger=failing_trigger,
        **extra,
    )
    assert res['status'] == 'published'
    assert res['live_release'] == r_new
    assert res['body_text']['status'] == 'promoted'
    assert res['spicyengine_sync']['mode'] == 'async'
    assert res['spicyengine_sync']['status'] == 'warning'
    assert res['spicyengine_sync']['reason'] == 'trigger_failed'
    captured = capsys.readouterr()
    assert captured.out == ''
    assert '503' in captured.err
    summary_text = summary.read_text(encoding='utf-8')
    assert 'trigger_failed' in summary_text and '503' in summary_text
    assert trigger_calls == [r_new]
    assert archive_publish.STAGED_POINTER not in store.objects


def test_disabled_spicyengine_sync_mode_skips_trigger_and_health(tmp_path):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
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
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_manifest['files'][0],
        payload=b'PAR1-bt-2-PAR1', live=False,
    )
    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    res = archive_publish_job.commit_remote_staged(
        spec,
        expected_release_id=r_new,
        storage_factory=lambda **_: store,
        spicyengine_sync_mode='disabled',
        sync_trigger=lambda _: (_ for _ in ()).throw(AssertionError('trigger must not run')),
        health_fetcher=lambda *a: (_ for _ in ()).throw(AssertionError('health must not run')),
    )
    assert res['status'] == 'published'
    assert res['spicyengine_sync'] == {'mode': 'disabled', 'status': 'skipped'}


@pytest.mark.parametrize('entry', ['commit_staged', 'commit_remote_staged'])
def test_async_unconfigured_warns_and_writes_step_summary(tmp_path, monkeypatch, capsys, entry):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_old,
        detail_entry=dict(name='detail.parquet', sha256=sha256(b'd1').hexdigest(),
                          md5=md5(b'd1').hexdigest(), size=2, rows=1),
        payload=b'PAR1-bt-1-PAR1', live=True,
    )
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
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_manifest['files'][0],
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    if entry == 'commit_staged':
        work_dir = Path(spec['work'])
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
            status='staged', bucket='derived-fixture', **staged_res['staged'],
        )))

    summary = tmp_path / 'step-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    monkeypatch.delenv('SPICYENGINE_SYNC_MODE', raising=False)
    monkeypatch.delenv('SPICYENGINE_SYNC_DISABLED', raising=False)

    fn = getattr(archive_publish_job, entry)
    extra = {'expected_release_id': r_new} if entry == 'commit_remote_staged' else {}
    res = fn(spec, storage_factory=lambda **_: store, spicyengine_origin=None, spicyengine_sync_url=None, **extra)

    assert res['status'] == 'published'
    assert res['spicyengine_sync'] == {'mode': 'async', 'status': 'warning', 'reason': 'unconfigured'}
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'SPICYENGINE_SYNC_DISABLED=true' in captured.err
    summary_text = summary.read_text(encoding='utf-8')
    assert 'SpicyEngine Sync Warning' in summary_text
    assert 'unconfigured' in summary_text


@pytest.mark.parametrize('entry', ['commit_staged', 'commit_remote_staged'])
@pytest.mark.parametrize('health_case', ['synced', 'release_drift', 'unhealthy', 'health_check_failed'])
def test_async_origin_health_probe_reports_sync_or_drift_without_blocking(
    tmp_path, monkeypatch, capsys, entry, health_case,
):
    store = SyncStore()
    native = Native(store)

    first_dir = tmp_path / 'first'
    first_artifacts, first_manifest = candidate(first_dir, payload=b'release-one')
    r_old = first_manifest['release_id']
    launch(first_dir, store=store, native=native, artifacts=first_artifacts)
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_old,
        detail_entry=dict(name='detail.parquet', sha256=sha256(b'd1').hexdigest(),
                          md5=md5(b'd1').hexdigest(), size=2, rows=1),
        payload=b'PAR1-bt-1-PAR1', live=True,
    )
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
    _stage_body_text_export(
        store, bucket='derived-fixture', release_id=r_new, detail_entry=second_manifest['files'][0],
        payload=b'PAR1-bt-2-PAR1', live=False,
    )

    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    if entry == 'commit_staged':
        work_dir = Path(spec['work'])
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / 'staged-publication.json').write_text(json.dumps(dict(
            status='staged', bucket='derived-fixture', **staged_res['staged'],
        )))

    summary = tmp_path / 'step-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    origin = 'https://spicyengine.example.test'

    def fake_health(url, timeout):
        assert url == f'{origin}/v1/health'
        assert timeout == 15.0
        if health_case == 'synced':
            return {'release_id': r_new, 'serenedb': {'connected': True}}
        if health_case == 'release_drift':
            return {'release_id': r_old, 'serenedb': {'connected': True}}
        if health_case == 'unhealthy':
            return {'release_id': r_new, 'serenedb': {'connected': False}}
        raise TimeoutError('timed out')

    fn = getattr(archive_publish_job, entry)
    extra = {'expected_release_id': r_new} if entry == 'commit_remote_staged' else {}
    res = fn(
        spec,
        storage_factory=lambda **_: store,
        spicyengine_origin=origin,
        spicyengine_sync_url=None,
        spicyengine_sync_mode='async',
        health_fetcher=fake_health,
        **extra,
    )
    assert res['status'] == 'published'
    assert json.loads(store.objects['viewer-publications/manifest.json'])['release_id'] == r_new
    sync = res['spicyengine_sync']
    assert sync['mode'] == 'async'
    assert sync['origin'] == origin
    captured = capsys.readouterr()
    assert captured.out == ''
    err = captured.err
    if health_case == 'synced':
        assert sync == {'mode': 'async', 'status': 'synced', 'origin': origin, 'observed_release_id': r_new}
        assert err == ''
        assert not summary.exists()
    elif health_case == 'release_drift':
        assert sync['status'] == 'warning'
        assert sync['reason'] == 'release_drift'
        assert sync['observed_release_id'] == r_old
        assert sync['expected_release_id'] == r_new
        assert 'SPICYENGINE_MISMATCH' in err
        assert 'release_drift' in summary.read_text(encoding='utf-8')
    elif health_case == 'unhealthy':
        assert sync['status'] == 'warning'
        assert sync['reason'] == 'unhealthy'
        assert 'serenedb disconnected' in err
        assert 'unhealthy' in summary.read_text(encoding='utf-8')
    else:
        assert sync['status'] == 'warning'
        assert sync['reason'] == 'health_check_failed'
        assert sync['error_type'] == 'TimeoutError'
        assert 'TimeoutError' in err
        assert 'health_check_failed' in summary.read_text(encoding='utf-8')


def test_async_trigger_takes_precedence_over_origin_and_sanitizes_summary_edges(tmp_path, monkeypatch, capsys):
    # 1. Trigger + origin both set: trigger runs and health probe is skipped.
    calls = []
    res = archive_publish_job._trigger_async_spicyengine_sync(
        lambda rid: (calls.append(rid), 202)[1],
        'a' * 64,
        spicyengine_origin='https://spicyengine.example.test',
        health_fetcher=lambda *a: (_ for _ in ()).throw(AssertionError('health probe must not run')),
    )
    assert res == {'mode': 'async', 'status': 'triggered', 'response': 202}
    assert calls == ['a' * 64]
    captured = capsys.readouterr()
    assert captured.out == '' and captured.err == ''

    # 2. Whitespace-only origin normalizes to unconfigured; whitespace GITHUB_STEP_SUMMARY creates no file.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', '   ')
    res_unconf = archive_publish_job._trigger_async_spicyengine_sync(None, 'b' * 64, spicyengine_origin='   ')
    assert res_unconf == {'mode': 'async', 'status': 'warning', 'reason': 'unconfigured'}
    assert list(tmp_path.iterdir()) == []
    assert capsys.readouterr().out == ''

    # 3. Symlink GITHUB_STEP_SUMMARY is ignored without writing target.
    target = tmp_path / 'target.md'
    target.write_text('keep', encoding='utf-8')
    link = tmp_path / 'summary-link.md'
    link.symlink_to(target)
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(link))
    archive_publish_job._trigger_async_spicyengine_sync(None, 'b' * 64, spicyengine_origin=None)
    assert target.read_text(encoding='utf-8') == 'keep'
    capsys.readouterr()

    # 4. Newlines and backticks in external /v1/health payload are neutralized in Markdown summary.
    summary = tmp_path / 'sanitized-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    res_inj = archive_publish_job._trigger_async_spicyengine_sync(
        None,
        'c' * 64,
        spicyengine_origin='https://spicyengine.example.test',
        health_fetcher=lambda *a: {'release_id': 'bad`id\n## Injected\r\n[link](https://evil.test)'},
    )
    assert res_inj['reason'] == 'release_drift'
    lines = [line for line in summary.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert lines[0] == '### SpicyEngine Sync Warning'
    assert not any(line.startswith('## Injected') for line in lines)
    obs_line = next(line for line in lines if 'observed_release_id' in line)
    assert '``bad`id ## Injected [link](https://evil.test)``' in obs_line


def test_commit_staged_blocking_mode_and_cli_stdout_json_purity(tmp_path, monkeypatch, capsys):
    job_dir = tmp_path / 'job'
    job_dir.mkdir()
    spec = publish_spec(job_dir)
    spec['bucket'] = 'derived-fixture'
    spec['_model'] = {'captures': {'kind': 'parquet'}}
    with pytest.raises(ValueError, match='SpicyEngine origin is required for commit_staged in blocking mode'):
        archive_publish_job.commit_staged(
            spec,
            spicyengine_origin='   ',
            spicyengine_sync_mode='blocking',
        )
    for fn_name in ('commit_staged', 'commit_remote_staged'):
        with pytest.raises(ValueError, match='allow_missing_spicyengine_origin must be boolean'):
            getattr(archive_publish_job, fn_name)(
                spec,
                spicyengine_origin=None,
                spicyengine_sync_mode='blocking',
                allow_missing_spicyengine_origin='false',
            )

    # Verify CLI main() prints strictly valid JSON on stdout and honors SPICYENGINE_SYNC_DISABLED=true.
    spec_path = job_dir / 'publish.json'
    spec_path.write_text(json.dumps({
        'version': 1, 'bucket': 'derived-fixture', 'work': 'work',
        'model_spec': {'path': 'model.json'}, 'public_origin': 'https://archive.example.test',
        'receipt_keys': [], 'provenance': [], 'run': {'id': 'r1'},
        'targets': {'path': 'targets.json'}, 'contract_next_release': 'next',
    }))
    captured_calls = []

    def fake_commit_staged(loaded, **kwargs):
        captured_calls.append(kwargs)
        if kwargs['spicyengine_sync_mode'] == 'disabled':
            sync = {'mode': 'disabled', 'status': 'skipped'}
        else:
            sync = archive_publish_job._trigger_async_spicyengine_sync(None, 'd' * 64)
        return {'status': 'published', 'release_id': 'd' * 64, 'spicyengine_sync': sync}

    monkeypatch.setattr(archive_publish_job, 'load_spec', lambda p: spec)
    monkeypatch.setattr(archive_publish_job, 'commit_staged', fake_commit_staged)

    summary_disabled = tmp_path / 'disabled-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary_disabled))
    monkeypatch.setenv('SPICYENGINE_SYNC_DISABLED', 'true')
    monkeypatch.delenv('SPICYENGINE_ORIGIN', raising=False)
    monkeypatch.delenv('SPICYENGINE_SYNC_URL', raising=False)
    monkeypatch.delenv('SPICYENGINE_SYNC_MODE', raising=False)
    assert archive_publish_job.main(['--spec', str(spec_path), '--commit-staged']) == 0
    out_disabled = capsys.readouterr()
    assert json.loads(out_disabled.out)['spicyengine_sync'] == {'mode': 'disabled', 'status': 'skipped'}
    assert out_disabled.err == ''
    assert not summary_disabled.exists()
    assert captured_calls[-1]['allow_missing_spicyengine_origin'] is True

    summary_async = tmp_path / 'async-summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary_async))
    monkeypatch.delenv('SPICYENGINE_SYNC_DISABLED', raising=False)
    assert archive_publish_job.main(['--spec', str(spec_path), '--commit-staged']) == 0
    out_async = capsys.readouterr()
    parsed = json.loads(out_async.out)
    assert parsed['spicyengine_sync'] == {'mode': 'async', 'status': 'warning', 'reason': 'unconfigured'}
    assert 'SPICYENGINE_SYNC_DISABLED=true' in out_async.err
    assert 'unconfigured' in summary_async.read_text(encoding='utf-8')
    assert captured_calls[-1]['allow_missing_spicyengine_origin'] is False

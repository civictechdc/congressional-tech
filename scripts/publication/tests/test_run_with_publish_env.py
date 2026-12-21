"""Focused tests for scripts/publication/run-with-publish-env.py."""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'run-with-publish-env.py'


def _load_module():
    spec = importlib.util.spec_from_file_location('run_with_publish_env', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_remote_runtime(main: Path) -> None:
    remote_dir = main / '.cache' / 'archive-release' / 'remote-runtime'
    remote_dir.mkdir(parents=True, exist_ok=True)
    (remote_dir / 'credentials.json').write_text(
        json.dumps(
            {
                'DOCSPEC_S3_ACCESS_KEY_ID': 'test-key',
                'DOCSPEC_S3_SECRET_ACCESS_KEY': 'test-secret',
            }
        ),
        encoding='utf-8',
    )
    (remote_dir / 'remote.json').write_text(
        json.dumps({'properties': {'s3.endpoint': f'https://{"a" * 32}.r2.cloudflarestorage.com'}}),
        encoding='utf-8',
    )
    (remote_dir / 'limits.json').write_text(
        json.dumps({'memory_bytes': 24 << 30, 'compute_threads': 2}),
        encoding='utf-8',
    )
    (remote_dir / 'runtime.json').write_text(
        json.dumps({'limits': 'limits.json'}),
        encoding='utf-8',
    )


def _init_git_repo_and_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / 'main-checkout'
    worktree = tmp_path / 'linked-wt'
    main.mkdir()
    subprocess.run(['git', 'init', '-b', 'main'], cwd=main, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=main, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.name', 'Test User'], cwd=main, check=True, capture_output=True)
    (main / 'README.md').write_text('seed\n', encoding='utf-8')
    subprocess.run(['git', 'add', 'README.md'], cwd=main, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'init'], cwd=main, check=True, capture_output=True)
    subprocess.run(
        ['git', 'worktree', 'add', '-b', 'wt', str(worktree)],
        cwd=main,
        check=True,
        capture_output=True,
    )
    return main.resolve(), worktree.resolve()


def _write_fake_node(bin_dir: Path, version: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    node = bin_dir / 'node'
    node.write_text(f'#!/bin/sh\necho "{version}"\n', encoding='utf-8')
    node.chmod(0o755)
    return node


def test_help_exits_zero():
    result = subprocess.run([sys.executable, str(SCRIPT), '--help'], capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert 'usage:' in result.stdout.lower()


def test_resolve_repo_and_main_from_linked_worktree_subdir(tmp_path: Path):
    mod = _load_module()
    main, worktree = _init_git_repo_and_worktree(tmp_path)
    subdir = worktree / 'nested'
    subdir.mkdir()
    resolved_repo, resolved_main = mod.resolve_repo_and_main(subdir)
    assert resolved_repo == worktree
    assert resolved_main == main


def test_build_publish_env_strips_overrides_and_selects_newest_node22(tmp_path: Path, monkeypatch):
    mod = _load_module()
    main, worktree = _init_git_repo_and_worktree(tmp_path)
    _seed_remote_runtime(main)

    old_path_node = tmp_path / 'old-bin'
    _write_fake_node(old_path_node, 'v20.11.0')
    fake_home = tmp_path / 'home'
    _write_fake_node(fake_home / '.nvm/versions/node/v22.9.0/bin', 'v22.9.0')
    newest = fake_home / '.nvm/versions/node/v22.24.1/bin'
    _write_fake_node(newest, 'v22.24.1')

    monkeypatch.setenv('PATH', str(old_path_node))
    monkeypatch.setenv('SPICYGOV_RAW_ROOT', '/should/be/removed')
    monkeypatch.setenv('R2_ALLOW_SHRINK', '1')
    monkeypatch.setenv('R2_MIN_SIZE_RATIO', '0.1')

    env = mod.build_publish_env(main, worktree, home=fake_home)
    for key in ('SPICYGOV_RAW_ROOT', 'R2_ALLOW_SHRINK', 'R2_MIN_SIZE_RATIO'):
        assert key not in env
    assert env['CLOUDFLARE_ACCOUNT_ID'] == 'a' * 32
    assert env['DOCSPEC_JOB_CONFIG'] == str(worktree / '.cache/local-runtime/runtime.json')
    assert env['PATH'].split(os.pathsep)[0] == str(newest)


def test_find_node_bin_selects_newest_node22_plus(tmp_path: Path):
    mod = _load_module()

    both_home = tmp_path / 'both-home'
    _write_fake_node(both_home / '.nvm/versions/node/v22.10.0/bin', 'v22.10.0')
    v24_both = both_home / '.nvm/versions/node/v24.1.0/bin'
    _write_fake_node(v24_both, 'v24.1.0')
    assert mod.find_node_bin('', home=both_home) == v24_both

    v24_only_home = tmp_path / 'v24-only-home'
    v24_only = v24_only_home / '.nvm/versions/node/v24.1.0/bin'
    _write_fake_node(v24_only, 'v24.1.0')
    assert mod.find_node_bin('', home=v24_only_home) == v24_only

    old_only_home = tmp_path / 'old-only-home'
    _write_fake_node(old_only_home / '.nvm/versions/node/v21.7.0/bin', 'v21.7.0')
    assert mod.find_node_bin('', home=old_only_home) is None


@pytest.mark.parametrize('path_value', ['', None])
def test_build_publish_env_avoids_trailing_path_separator(tmp_path: Path, monkeypatch, path_value: str | None):
    mod = _load_module()
    main, worktree = _init_git_repo_and_worktree(tmp_path)
    _seed_remote_runtime(main)

    fake_home = tmp_path / 'home'
    v24_bin = fake_home / '.nvm/versions/node/v24.1.0/bin'
    _write_fake_node(v24_bin, 'v24.1.0')

    if path_value is None:
        monkeypatch.delenv('PATH', raising=False)
    else:
        monkeypatch.setenv('PATH', path_value)

    env = mod.build_publish_env(main, worktree, home=fake_home)
    assert env['PATH'] == str(v24_bin)
    assert not env['PATH'].endswith(os.pathsep)


def test_lock_persists_across_exec_and_propagates_exit_and_signal(tmp_path: Path):
    main, worktree = _init_git_repo_and_worktree(tmp_path)
    _seed_remote_runtime(main)
    lock_path = main / '.cache' / 'archive-release' / 'nightly' / 'lock'
    base_env = dict(os.environ)

    def _can_lock() -> bool:
        with lock_path.open('a') as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    child_hold = (
        'import json, os, sys\n'
        'fd = int(os.environ["CT_NIGHTLY_LOCK_FD"])\n'
        'os.fstat(fd)\n'
        'print(json.dumps({"pid": os.getpid(), "fd": fd}), flush=True)\n'
        'sys.stdin.read()\n'
    )
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), '--lock', '--', sys.executable, '-c', child_hold],
        cwd=worktree,
        env=base_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = proc.stdout.readline()
        assert ready, proc.stderr.read()
        payload = json.loads(ready)
        assert payload['pid'] == proc.pid
        assert payload['fd'] >= 3
        assert not _can_lock(), 'lock must remain held while execd child is running'
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    assert _can_lock(), 'lock must release automatically when execd child exits'

    nonzero = subprocess.run(
        [sys.executable, str(SCRIPT), '--lock', '--', sys.executable, '-c', 'raise SystemExit(42)'],
        cwd=worktree,
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert nonzero.returncode == 42
    assert _can_lock()

    sig_proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), '--lock', '--', sys.executable, '-c', child_hold],
        cwd=worktree,
        env=base_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = sig_proc.stdout.readline()
        assert ready, sig_proc.stderr.read()
        assert json.loads(ready)['pid'] == sig_proc.pid
        assert not _can_lock()
        sig_proc.terminate()
        assert sig_proc.wait(timeout=10) == -signal.SIGTERM
    finally:
        if sig_proc.poll() is None:
            sig_proc.kill()
            sig_proc.wait(timeout=5)
    assert _can_lock(), 'lock must release automatically after SIGTERM'


def test_lock_passes_inherited_fd_and_refuses_contention(tmp_path: Path):
    main, worktree = _init_git_repo_and_worktree(tmp_path)
    _seed_remote_runtime(main)
    lock_path = main / '.cache' / 'archive-release' / 'nightly' / 'lock'

    base_env = dict(os.environ)
    base_env.update(
        SPICYGOV_RAW_ROOT='/should/strip',
        R2_ALLOW_SHRINK='1',
        R2_MIN_SIZE_RATIO='0.5',
    )
    child = (
        'import fcntl, json, os\n'
        'fd = int(os.environ["CT_NIGHTLY_LOCK_FD"])\n'
        'os.fstat(fd)\n'
        'print(json.dumps({\n'
        '    "fd": fd,\n'
        '    "stripped": [k for k in ("SPICYGOV_RAW_ROOT", "R2_ALLOW_SHRINK", "R2_MIN_SIZE_RATIO") if k in os.environ],\n'
        '    "account": os.environ["CLOUDFLARE_ACCOUNT_ID"],\n'
        '    "job_config": os.environ["DOCSPEC_JOB_CONFIG"],\n'
        '}))\n'
    )
    ok = subprocess.run(
        [sys.executable, str(SCRIPT), '--lock', '--', sys.executable, '-c', child],
        cwd=worktree,
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    payload = json.loads(ok.stdout)
    assert payload['fd'] >= 3
    assert payload['stripped'] == []
    assert payload['account'] == 'a' * 32
    assert payload['job_config'] == str(worktree / '.cache/local-runtime/runtime.json')

    # Holding the lock exclusively must cause a second --lock invocation to exit non-zero.
    assert lock_path.is_file()
    with lock_path.open('a') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocked = subprocess.run(
            [sys.executable, str(SCRIPT), '--lock', '--', sys.executable, '-c', 'print("must not run")'],
            cwd=worktree,
            env=base_env,
            capture_output=True,
            text=True,
            check=False,
        )
    assert blocked.returncode != 0
    assert 'nightly archive writer is active' in blocked.stderr
    assert 'must not run' not in blocked.stdout

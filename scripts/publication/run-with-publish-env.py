#!/usr/bin/env python3
"""Launch a publication command with the local publisher environment and optional nightly lock."""
from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

STRIPPED_ENV_KEYS = ('SPICYGOV_RAW_ROOT', 'R2_ALLOW_SHRINK', 'R2_MIN_SIZE_RATIO')
MIN_NODE_MAJOR = 22
_NVM_VERSION_RE = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')


def _git_path(repo: Path, *args: str) -> Path:
    result = subprocess.run(
        ['git', 'rev-parse', '--path-format=absolute', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return Path(result.stdout.strip())


def resolve_repo_and_main(start: Path | None = None) -> tuple[Path, Path]:
    """Return `(worktree_root, main_checkout)` via git common-dir metadata."""
    cwd = Path(start) if start is not None else Path.cwd()
    worktree = _git_path(cwd, '--show-toplevel')
    common_dir = _git_path(cwd, '--git-common-dir')
    return worktree, common_dir.parent


def _node_major(executable: str | Path) -> int | None:
    try:
        result = subprocess.run(
            [str(executable), '--version'],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    match = re.match(r'^v?(\d+)(?:\.|$)', result.stdout.strip())
    return int(match.group(1)) if match else None


def find_node_bin(path_value: str | None = None, *, home: Path | None = None) -> Path | None:
    """Return an nvm Node 22+ bin directory when PATH lacks Node 22+."""
    existing = shutil.which('node', path=path_value)
    if existing and (major := _node_major(existing)) is not None and major >= MIN_NODE_MAJOR:
        return None
    nvm_root = (home if home is not None else Path.home()) / '.nvm' / 'versions' / 'node'
    candidates: list[tuple[tuple[int, int, int], Path]] = []
    if nvm_root.is_dir():
        for entry in nvm_root.glob('v*'):
            match = _NVM_VERSION_RE.match(entry.name)
            node = entry / 'bin' / 'node'
            if not match or not node.is_file() or not os.access(node, os.X_OK):
                continue
            version = tuple(int(part) for part in match.groups())
            if version[0] >= MIN_NODE_MAJOR:
                candidates.append((version, entry / 'bin'))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def build_publish_env(main: Path, repo: Path, *, home: Path | None = None) -> dict[str, str]:
    """Build the local publisher environment with unsafe override keys removed."""
    scripts_dir = Path(__file__).resolve().parents[1]
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from nightly_publish import publish_env

    env = publish_env(main, repo)
    for key in STRIPPED_ENV_KEYS:
        env.pop(key, None)
    node_bin = find_node_bin(env.get('PATH'), home=home)
    if node_bin is not None:
        env['PATH'] = str(node_bin) + (os.pathsep + env['PATH'] if env.get('PATH') else '')
    return env


def run_command(command: list[str], *, env: dict[str, str], lock_path: Path | None = None) -> int:
    """Run `command`, optionally holding the exclusive non-blocking nightly writer lock."""
    if lock_path is None:
        os.execvpe(command[0], command, env)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('The local nightly archive writer is active') from None
        fd = lease.fileno()
        os.set_inheritable(fd, True)
        locked_env = dict(env, CT_NIGHTLY_LOCK_FD=str(fd))
        os.execvpe(command[0], command, locked_env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--lock',
        action='store_true',
        help='Hold <main>/.cache/archive-release/nightly/lock and pass CT_NIGHTLY_LOCK_FD to the child.',
    )
    parser.add_argument('command', nargs=argparse.REMAINDER, help='Command and arguments to run.')
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == '--':
        command = command[1:]
    if not command:
        parser.error('a command is required')
    try:
        repo, main_checkout = resolve_repo_and_main()
    except subprocess.CalledProcessError as error:
        parser.error(f'failed to resolve git checkout paths: {error}')
    env = build_publish_env(main_checkout, repo)
    lock_path = main_checkout / '.cache' / 'archive-release' / 'nightly' / 'lock' if args.lock else None
    return run_command(command, env=env, lock_path=lock_path)


if __name__ == '__main__':
    raise SystemExit(main())

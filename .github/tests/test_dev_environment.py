"""Prerequisite failures must stop before tests; inventory covers new files."""
from contextlib import suppress
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('development_tools', ROOT / 'scripts/dev.py')
dev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev)


def test_runtime_and_dependency_pins_trigger_validation():
    workflow = yaml.load((ROOT / '.github/workflows/validate-explorer.yml').read_text(), Loader=yaml.BaseLoader)
    paths = set(workflow['on']['pull_request']['paths'])
    assert {'.python-version', 'pyproject.toml', 'uv.lock', 'test-suites.toml'} <= paths
    config = dev.declaration()
    for import_root in config['environment']['imports'].values():
        pkg_glob = '/'.join(Path(import_root).parts[:2]) + '/**'
        assert pkg_glob in paths, f'{pkg_glob} missing from validate-explorer.yml pull_request.paths'


def test_inventory_rejects_new_unassigned_test(monkeypatch):
    monkeypatch.setattr(dev, 'run', lambda *a, **kw: SimpleNamespace(stdout='docs/experiments/new/test_new.py\0'))
    with pytest.raises(ValueError, match='Unassigned test: docs/experiments/new/test_new.py'):
        dev.inventory(dev.declaration())


def test_owned_diagnostics_timeout_stops_a_term_ignoring_descendant(tmp_path):
    pid_file = tmp_path / 'native-version-probe.pid'
    launcher = 'import subprocess, sys; subprocess.run([sys.executable, "-c", *sys.argv[1:]])'
    descendant = '''
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(12)
'''

    def live_descendant():
        if not pid_file.is_file():
            return None
        pid = int(pid_file.read_text())
        result = subprocess.run(['ps', '-ww', '-p', str(pid), '-o', 'stat=,command='],
                                capture_output=True, text=True, timeout=5)
        if result.returncode not in (0, 1):
            result.check_returncode()
        state, _, command = result.stdout.strip().partition(' ')
        if state and not state.startswith('Z') and str(pid_file) in command:
            return pid
        return None

    command = [sys.executable, '-c', launcher, descendant, str(pid_file)]
    try:
        with pytest.raises(subprocess.TimeoutExpired) as error:
            dev.run(command, timeout=3, own_group=True)
        assert error.value.cmd == command
        assert pid_file.is_file(), 'native version probe never started'
        assert live_descendant() is None, 'diagnostics timed out but left the native version probe alive'
    finally:
        if (pid := live_descendant()) is not None:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_all_fourteen_experiment_files_are_explicit_active_regressions():
    config = dev.declaration()
    declared = set(config['lanes']['active-experiment-regression']['roots'])
    existing = {str(path.relative_to(ROOT)) for path in (ROOT / 'docs/experiments').rglob('test_*.py')}
    assert declared == existing
    assert len(declared) == 2
    assert not config['lanes']['frozen-reproduction']['roots']


@pytest.mark.parametrize('failure', ['missing_poppler', 'wrong_poppler', 'missing_ps', 'wrong_checkout', 'wrong_pyarrow', 'wrong_python',
                                     'foreign_interpreter'])
def test_doctor_fails_before_pytest_with_actionable_reason(monkeypatch, failure):
    config = dev.declaration()
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[0].startswith('/bin/'):
            # Ubuntu 24.04's apt poppler-utils prints 24.02.0 to stderr.
            release = '24.02.0' if failure == 'wrong_poppler' else config['environment']['poppler']['version']
            return SimpleNamespace(stdout='', stderr=f'{Path(command[0]).name} version {release}\nCopyright')
        if 'import pyarrow' in command[2]:
            return SimpleNamespace(stdout='0.0' if failure == 'wrong_pyarrow' else '25.0.1')
        name = command[-1]
        source = '/different-checkout' if failure == 'wrong_checkout' else str(ROOT / config['environment']['imports'][name])
        return SimpleNamespace(stdout=source + '/' + name + '/__init__.py')

    monkeypatch.setattr(dev, 'run', run)
    if failure == 'wrong_python':
        monkeypatch.setattr(dev.sys, 'version_info', (3, 12, 99))
    if failure == 'foreign_interpreter':  # Another checkout's .venv, with PYTHONPATH aimed here (cluster C).
        monkeypatch.setattr(dev.sys, 'prefix', '/other-checkout/.venv')
    monkeypatch.setattr(dev.shutil, 'which', lambda command: None
                        if failure == 'missing_poppler' or (failure == 'missing_ps' and command == 'ps')
                        else '/bin/' + command)
    monkeypatch.setattr(dev, 'inventory', lambda config: None)
    expected = {'missing_poppler': 'Missing pdfinfo; remedy:',
                'wrong_poppler': 'pdfinfo: reports "pdfinfo version 24.02.0", pinned "pdfinfo version 26.10.0"; remedy:',
                'missing_ps': 'Missing ps; remedy:',
                'wrong_checkout': 'outside this checkout', 'wrong_pyarrow': 'expected locked 25.0.1',
                'wrong_python': 'Python 3.12.13 required by .python-version',
                'foreign_interpreter': "not this checkout's .venv"}
    with pytest.raises(ValueError, match=expected[failure]):
        dev.test(config, 'production-offline', [], [])
    assert not any('pytest' in command for command in calls)


def test_missing_baseline_never_fetches_during_test_preflight(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(dev, 'run', run)
    with pytest.raises(ValueError, match='prepare-baseline before tests'):
        dev.baseline(dev.declaration())
    assert calls == [['git', 'cat-file', '-e', dev.declaration()['baseline']['commit'] + '^{commit}']]


def test_wrong_historical_parser_hash_fails(monkeypatch):
    monkeypatch.setattr(dev, 'run', lambda *a, **kw: SimpleNamespace(stdout=''))
    monkeypatch.setattr(dev.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=b'wrong parser'))
    with pytest.raises(ValueError, match='Baseline parser hash differs'):
        dev.baseline(dev.declaration())


def test_frozen_reproduction_requires_separate_runtime():
    with pytest.raises(ValueError, match='separately frozen runtime'):
        dev.test(dev.declaration(), 'frozen-reproduction', [], [])


def test_setup_fetches_only_declared_commit_then_verifies_parser(monkeypatch):
    config = dev.declaration()
    commit = config['baseline']['commit']
    parser = config['baseline']['parser']
    source = subprocess.run(['git', 'show', commit + ':' + parser], cwd=ROOT,
                            check=True, capture_output=True).stdout
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1] == 'cat-file':
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(stdout=commit)

    monkeypatch.setattr(dev, 'run', run)
    monkeypatch.setattr(dev.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=source))
    assert commit in dev.baseline(config, fetch=True)
    assert ['git', 'fetch', '--no-tags', '--depth=1', 'origin', commit] in calls


def test_native_lane_requires_one_explicit_local_runtime_before_pytest(monkeypatch):
    monkeypatch.delenv('DOCSPEC_JOB_CONFIG', raising=False)
    assert dev.declaration()['lanes']['production-offline']['required_job_config_env'] == 'DOCSPEC_JOB_CONFIG'
    with pytest.raises(ValueError, match='DOCSPEC_JOB_CONFIG.*explicit.*runtime'):
        dev.job_runtime(dev.declaration(), 'production-offline')


@pytest.mark.parametrize('settings', [{}, {'version': 1, 'remote': 'not-to-be-opened'},
                                     {'version': 1, 'credentials': 'not-to-be-opened'}])
def test_native_runtime_refuses_bad_shape_and_credentials_without_loading_them(tmp_path, monkeypatch, settings):
    import json
    from docspec_client import NativeDatasets
    config = tmp_path / 'runtime.json'
    config.write_text(json.dumps(settings))
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(config))
    def forbidden(*args, **kwargs):
        pytest.fail('configuration must refuse before credential-aware loader')
    monkeypatch.setattr(NativeDatasets, 'from_config', forbidden)
    with pytest.raises(ValueError, match='DOCSPEC_JOB_CONFIG'):
        dev.job_runtime(dev.declaration(), 'production-offline')


def test_native_runtime_verifies_pins_without_starting_engine(tmp_path, monkeypatch):
    import json
    from hashlib import sha256
    binary = tmp_path / 'engine'
    binary.write_bytes(b'\xcf\xfa\xed\xfeauthored fixture')
    binary.chmod(0o755)
    limits = tmp_path / 'limits.json'
    limits.write_text('{}')
    config = tmp_path / 'runtime.json'
    settings = dict(version=1, binary=str(binary), workspace=str(tmp_path / 'workspace'), limits=str(limits),
                    source_revision='1' * 40, binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                    platform='darwin-arm64', build_features=['remote'])
    config.write_text(json.dumps(settings))
    pin = write_pin(tmp_path / 'pin.json', binary)
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(config))
    def forbidden(*args, **kwargs):
        pytest.fail('preflight must not execute native code')
    monkeypatch.setattr(dev.subprocess, 'run', forbidden)
    dev.job_runtime(dev.declaration(), 'production-offline', pin_file=pin)
    assert not (tmp_path / 'workspace').exists()
    binary.write_bytes(b'changed')
    with pytest.raises(ValueError, match='DOCSPEC_JOB_CONFIG.*approved SHA-256'):
        dev.job_runtime(dev.declaration(), 'production-offline', pin_file=pin)


def write_pin(path, binary, *, revision='1' * 40):
    import json
    from hashlib import sha256
    path.write_text(json.dumps(dict(version=1, source_revision=revision, build_features=['remote'],
                                    required_capabilities=['request-deadline', 'owned-stdin-eof'],
                                    platforms={'darwin-arm64': {'sha256': sha256(binary.read_bytes()).hexdigest()}})))
    return path


def fake_engine(path, body=b'authored fixture'):
    path.write_bytes(b'\xcf\xfa\xed\xfe' + body)
    path.chmod(0o755)
    return path


def test_doctor_runs_the_lane_only_on_the_engine_this_checkout_pins(tmp_path, monkeypatch):
    """A config can describe its own binary truthfully and still name an engine the branch does not pin.

    Until 2026-11-02 doctor compared the binary only with the config's own claim, so
    branches pinned to eb40c54 tested on 5dae611 through the shared config, and a
    fallback config sent a 5dae611 branch back to eb40c54, both without a word.
    """
    import json
    from hashlib import sha256
    engine = fake_engine(tmp_path / 'engine')
    limits = tmp_path / 'limits.json'
    limits.write_text('{}')
    config = tmp_path / 'runtime.json'
    config.write_text(json.dumps(dict(version=1, binary=str(engine), workspace=str(tmp_path / 'workspace'),
                                      limits=str(limits), source_revision='1' * 40, platform='darwin-arm64',
                                      binary_sha256=sha256(engine.read_bytes()).hexdigest(), build_features=['remote'])))
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(config))
    other = write_pin(tmp_path / 'other-pin.json', fake_engine(tmp_path / 'other', b'other engine'), revision='2' * 40)
    with pytest.raises(ValueError, match='this checkout pins 22222222'):
        dev.job_runtime(dev.declaration(), 'production-offline', pin_file=other)
    dev.job_runtime(dev.declaration(), 'production-offline', pin_file=write_pin(tmp_path / 'pin.json', engine))


def test_each_engine_is_installed_once_at_its_content_address(tmp_path):
    """A rebuilt or swapped binary can never change under a config that names the pinned one.

    On 2026-11-02 a pinned binary was replaced in place and running jobs failed; the
    eb40c54 config still names a cargo target/ path that every build overwrites.
    """
    import json
    import os
    (tmp_path / 'target').mkdir()
    engine = fake_engine(tmp_path / 'target' / 'docspec')
    pin = write_pin(tmp_path / 'pin.json', engine)
    limits = tmp_path / 'limits.json'
    limits.write_text(json.dumps(dict(compute_threads=4)))
    store = tmp_path / 'store'
    first = dev.write_local_runtime(binary=engine, limits=limits, out=tmp_path / 'a' / 'runtime.json',
                                    platform='darwin-arm64', pin_file=pin, store=store)
    digest = json.loads(pin.read_text())['platforms']['darwin-arm64']['sha256']
    installed = store / 'darwin-arm64' / digest / 'docspec'
    assert json.loads(first.read_text())['binary'] == str(installed)
    assert installed.read_bytes() == engine.read_bytes() and not os.access(installed, os.W_OK)
    engine.write_bytes(b'rebuilt in place')
    second = dev.write_local_runtime(binary=None, limits=limits, out=tmp_path / 'b' / 'runtime.json',
                                     platform='darwin-arm64', pin_file=pin, store=store)
    assert json.loads(second.read_text())['binary'] == str(installed)
    with pytest.raises(ValueError, match='this checkout pins'):
        dev.write_local_runtime(binary=engine, limits=limits, out=tmp_path / 'c' / 'runtime.json',
                                platform='darwin-arm64', pin_file=write_pin(tmp_path / 'p2.json', fake_engine(
                                    tmp_path / 'e2', b'pinned elsewhere')), store=store)
    with pytest.raises(ValueError, match='not in the runtime store'):
        dev.write_local_runtime(binary=None, limits=limits, out=tmp_path / 'd' / 'runtime.json',
                                platform='darwin-arm64', pin_file=tmp_path / 'p2.json', store=store)
    installed.chmod(0o755)
    installed.write_bytes(b'tampered')
    with pytest.raises(ValueError, match='other bytes than its address'):
        dev.write_local_runtime(binary=None, limits=limits, out=tmp_path / 'e' / 'runtime.json',
                                platform='darwin-arm64', pin_file=pin, store=store)
    assert installed.read_bytes() == b'tampered'  # Evidence stays for inspection; never repaired in place.


def test_a_direct_pytest_session_refuses_another_checkouts_workspace_code(tmp_path):
    """pytest itself, not only dev.py doctor, refuses code that resolves outside this checkout.

    The 2026-11-02 re-check of cluster C ran another checkout's .venv/bin/pytest here;
    doctor never ran, and that checkout's packages were imported silently.
    """
    import os
    import sys
    shadow = tmp_path / 'shadow' / 'house_naming'
    shadow.mkdir(parents=True)
    (shadow / '__init__.py').write_text('')
    node = '.github/tests/test_dev_environment.py::test_frozen_reproduction_requires_separate_runtime'
    clean = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'DOCSPEC_JOB_CONFIG')}
    command = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', node]
    shadowed = subprocess.run(command, cwd=ROOT, env={**clean, 'PYTHONPATH': str(tmp_path / 'shadow')},
                              capture_output=True, text=True, timeout=120)
    assert shadowed.returncode != 0
    assert 'house_naming: import resolves outside this checkout' in shadowed.stdout + shadowed.stderr
    assert subprocess.run(command, cwd=ROOT, env=clean, capture_output=True, timeout=120).returncode == 0


def test_a_path_run_says_it_is_not_a_lane_result(monkeypatch, capsys):
    """Cluster C reported 724 passing tests from --path runs; the 63 failures were in files it never ran."""
    config = dev.declaration()
    files = dev.inventory(config)
    total = sum(1 for path in files if any(
        path.startswith(root.rstrip('/') + '/') or path == root for root in config['lanes']['production-offline']['roots']))
    monkeypatch.setattr(dev, 'inventory', lambda config: files)
    monkeypatch.setattr(dev, 'doctor', lambda config, lane: None)
    monkeypatch.setattr(dev.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    capsys.readouterr()
    dev.test(config, 'production-offline', ['scripts/tests/test_process_rss.py'], [])
    assert f'production-offline (partial: 1 of {total} lane files; not a lane result): exit 0' in capsys.readouterr().out
    dev.test(config, 'production-offline', [], ['-k', 'anything'])
    assert 'not a lane result' in capsys.readouterr().out
    dev.test(config, 'production-offline', [], [])
    assert 'production-offline (full lane): exit 0' in capsys.readouterr().out


def test_write_local_runtime_passes_preflight_and_refuses_an_unpinned_binary(tmp_path, monkeypatch):
    """ct-3vub: pins come from the committed pin file; a different binary is refused."""
    import json
    from hashlib import sha256
    binary = tmp_path / 'engine'
    binary.write_bytes(b'\xcf\xfa\xed\xfeauthored fixture')
    binary.chmod(0o755)
    pin = write_pin(tmp_path / 'pin.json', binary)
    limits = tmp_path / 'limits.json'
    limits.write_text(json.dumps(dict(compute_threads=4, memory_bytes=1 << 30)))
    out = tmp_path / 'local' / 'runtime.json'
    store = tmp_path / 'store'
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(out))
    assert dev.write_local_runtime(binary=binary, limits=limits, out=out, platform='darwin-arm64', pin_file=pin,
                                   store=store) == out
    settings = json.loads(out.read_text())
    assert 'remote' not in settings and 'credentials' not in settings
    assert all(Path(settings[key]).is_absolute() for key in ('binary', 'limits', 'workspace'))
    dev.job_runtime(dev.declaration(), 'production-offline', pin_file=pin)
    other = tmp_path / 'other-engine'
    other.write_bytes(b'\xcf\xfa\xed\xferebuilt engine')
    other.chmod(0o755)
    refused = tmp_path / 'refused.json'
    with pytest.raises(ValueError, match='this checkout pins'):
        dev.write_local_runtime(binary=other, limits=limits, out=refused, platform='darwin-arm64', pin_file=pin,
                                store=tmp_path / 'other-store')
    assert list(tmp_path.glob('*refused.json*')) == []


def query_table(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    pq.write_table(pa.table({'sha': ['aa', 'bb'], 'n': [1, None]}), tmp_path / 'cited.parquet')
    return f'cited={tmp_path / "cited.parquet"}'


def test_query_prints_rows_a_reader_can_read_or_the_engines_json(tmp_path, capsys):
    """One statement on this checkout's local runtime, from an argument or a file; no job file to write (cause F)."""
    import json
    sql = 'SELECT sha, n FROM cited ORDER BY sha'
    assert dev.main(['query', sql, '--table', query_table(tmp_path)]) == 0
    assert capsys.readouterr().out == 'sha\tn\naa\t1\nbb\tNULL\n'  # columns in the statement's order
    assert dev.main(['query', 'SELECT n, sha FROM cited WHERE false', '--table', query_table(tmp_path)]) == 0
    assert capsys.readouterr().out == 'n\tsha\n'  # no rows still names the columns
    (tmp_path / 'q.sql').write_text('-- a committed SQL file\n' + sql + '\n')
    assert dev.main(['query', '--file', str(tmp_path / 'q.sql'), '--table', query_table(tmp_path), '--json']) == 0
    assert json.loads(capsys.readouterr().out) == [dict(sha='aa', n=1), dict(sha='bb', n=None)]
    assert dev.main(['query', sql, '--table', query_table(tmp_path), '--explain']) == 0
    plans = capsys.readouterr().out
    assert plans.startswith('logical_plan\n') and '\nphysical_plan\n' in plans and 'TableScan: cited' in plans
    assert dev.main(['query', sql, '--table', query_table(tmp_path), '--explain', '--analyze']) == 0
    assert 'Plan with Metrics\n' in capsys.readouterr().out


def test_a_stopped_query_leaves_no_engine_and_no_temporary_folder(tmp_path):
    """The watchdog stops a job with TERM, then KILL 5 s later; the query's folder (up to its scratch limit of
    spill) is removed on TERM. TERM goes to dev.py alone, so the engine is stopped by dev.py's exit path
    (subprocess.run kills its child), not by a signal of its own. Plants: no TERM handler leaves the folder;
    a handler that exits at once leaves the engine running."""
    import time
    temporary = tmp_path / 'tmp'
    temporary.mkdir()
    process = subprocess.Popen([sys.executable, str(ROOT / 'scripts/dev.py'), 'query',
                                'SELECT count(*) AS n FROM generate_series(1, 100000000000)'],  # about a minute
                               env={**os.environ, 'TMPDIR': str(temporary)}, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        while not list(temporary.glob('docspec-query-*/engine.log')) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert list(temporary.glob('docspec-query-*/engine.log')), process.stderr.read() if process.poll() else ''
        time.sleep(0.3)
        os.kill(process.pid, signal.SIGTERM)
        assert process.wait(timeout=5) != 0
        with pytest.raises(ProcessLookupError):  # nothing of the job is left running, the engine included
            os.killpg(process.pid, 0)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    assert list(temporary.iterdir()) == []


def test_query_says_the_engines_error_first(tmp_path, capsys):
    """The engine's code, then the failing statement where the engine names it (the one line's X2; a query job holds
    only its statement "query"), then the cause."""
    import re
    assert dev.main(['query', 'SELECT nope FROM cited', '--table', query_table(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert re.match(r'ERROR: query: (?:query \d+ "query": )?Schema error: No field named nope\.', err), err
    assert '[docspec-metric]' not in err


def test_query_refuses_a_lake_pin_held_elsewhere_before_loading_any_runtime(tmp_path, monkeypatch, capsys):
    """A production pin is on the object store: reading it needs the remote runtime and credentials, never opened here."""
    import json
    from docspec_client import NativeDatasets
    pin = tmp_path / 'captures.json'
    pin.write_text(json.dumps(dict(metadata_location='s3://bucket/captures/metadata/v1.metadata.json',
                                   table_uuid='11111111-1111-4111-8111-111111111111', snapshot=1, schema_id=0)))
    monkeypatch.setattr(NativeDatasets, 'from_config', lambda *a, **k: pytest.fail('no runtime may be loaded'))
    assert dev.main(['query', 'SELECT count(*) FROM captures', '--table', f'captures={pin}']) == 1
    assert 'remote runtime' in capsys.readouterr().err


def test_query_refuses_a_runtime_with_remote_or_credentials_without_loading_it(tmp_path, monkeypatch, capsys):
    import json
    from docspec_client import NativeDatasets
    config = tmp_path / 'runtime.json'
    config.write_text(json.dumps({'version': 1, 'remote': 'not-to-be-opened', 'credentials': 'not-to-be-opened'}))
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(config))
    monkeypatch.setattr(NativeDatasets, 'from_config', lambda *a, **k: pytest.fail('no runtime may be loaded'))
    assert dev.main(['query', 'SELECT 1 AS n']) == 1
    assert 'remote/credentials are forbidden' in capsys.readouterr().err


def linked_worktree(tmp_path):
    """A repository whose .gitignore covers data and environments, with one linked worktree."""
    repo, tree = tmp_path / 'repo', tmp_path / 'tree'
    git = lambda *args, cwd=repo: subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)
    repo.mkdir()
    git('init', '-q')
    (repo / '.gitignore').write_text('output/\n.venv/\n.cache\ndata/\n')
    git('add', '.gitignore')
    git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'init')
    git('worktree', 'add', '-q', str(tree))
    (tree / '.venv' / 'lib').mkdir(parents=True)
    (tree / '.venv' / 'lib' / 'site.py').write_text('environment')
    (tree / '.cache' / 'local-runtime').mkdir(parents=True)
    (tree / '.cache' / 'local-runtime' / 'runtime.json').write_text('{}')
    return repo, tree


def test_a_worktree_holding_ignored_data_is_not_removed(tmp_path):
    """2026-11-02: removing cluster C's worktree deleted its ignored output/c-probe/, impl-f's frozen inputs."""
    repo, tree = linked_worktree(tmp_path)
    (tree / 'output' / 'c-probe').mkdir(parents=True)
    (tree / 'output' / 'c-probe' / 'frozen.parquet').write_bytes(b'v21')
    with pytest.raises(ValueError, match='ignored data: output/c-probe/frozen.parquet'):
        dev.prune_worktree(tree, repo=repo, execute=True)
    assert (tree / 'output' / 'c-probe' / 'frozen.parquet').exists()
    dev.prune_worktree(tree, repo=repo, discard=['output/*'], execute=True)
    assert not tree.exists()


def test_a_worktree_with_only_rebuildable_files_is_removed(tmp_path):
    repo, tree = linked_worktree(tmp_path)
    assert dev.worktree_blockers(tree, repo=repo) == []
    dev.prune_worktree(tree, repo=repo, execute=True)
    assert not tree.exists()


def test_a_worktree_a_process_works_in_is_not_removed(tmp_path):
    import sys
    repo, tree = linked_worktree(tmp_path)
    reader = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'], cwd=tree)
    try:
        with pytest.raises(ValueError, match=f'in use by process {reader.pid}'):
            dev.prune_worktree(tree, repo=repo, execute=True)
    finally:
        reader.kill()
        reader.wait()
    assert tree.exists()


def test_only_linked_worktrees_can_be_pruned(tmp_path):
    repo, _ = linked_worktree(tmp_path)
    with pytest.raises(ValueError, match='not a linked worktree'):
        dev.prune_worktree(repo, repo=repo)


@pytest.mark.parametrize('relative', ['output/c-probe/build/frozen.parquet', '.cache/archive-release/target/x.json',
                                      'output/dist/run.json', 'data/.astro/notes.json'])
def test_data_under_a_build_named_directory_blocks_a_prune(tmp_path, relative):
    """green-rca: build/, dist/ and target/ at any depth counted as rebuildable, so --execute would delete data."""
    repo, tree = linked_worktree(tmp_path)
    data = tree / relative
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text('frozen')
    with pytest.raises(ValueError, match=f'ignored data: {relative}'):
        dev.prune_worktree(tree, repo=repo, execute=True)
    assert data.exists()


@pytest.mark.parametrize('relative', ['apps/site/dist/index.html', 'packages/source-fetch/target/release/x',
                                      'packages/congress_api/build/lib/a.py', 'apps/site/node_modules/a/b.js',
                                      'packages/a/src/b/__pycache__/c.pyc', '.cache/local-runtime/runtime.json'])
def test_rebuildable_output_at_a_package_root_does_not_block(relative):
    assert dev._disposable(relative)


def test_fast_subset_and_parallel_workers_isolate_workspaces_and_keep_honest_scope(tmp_path, monkeypatch, capsys):
    import json
    files = {
        'tests/test_fast_a.py',
        'tests/test_fast_b.py',
        'tests/test_unmeasured.py',  # Defaults to DEFAULT_SHARD_DURATION_MS (5000 ms) -> included in --fast
        'tests/test_slow_heavy.py',
    }
    durations = {
        'tests/test_fast_a.py': 400,
        'tests/test_fast_b.py': 4900,
        'tests/test_slow_heavy.py': 12000,
    }
    config = dict(lanes={'production-offline': {
        'roots': ['tests'], 'offline': True, 'marker': 'not loopback',
        'purpose': 'test lane', 'required_job_config_env': 'DOCSPEC_JOB_CONFIG',
    }})
    job_cfg = tmp_path / 'runtime.json'
    job_cfg.write_text(json.dumps({
        'binary': 'bin/docspec',
        'limits': 'limits.json',
        'workspace': str(tmp_path / 'shared-ws'),
    }))
    monkeypatch.setenv('DOCSPEC_JOB_CONFIG', str(job_cfg))
    monkeypatch.setattr(dev, 'inventory', lambda cfg: files)
    monkeypatch.setattr(dev, 'doctor', lambda cfg, lane_name=None: None)

    recorded = []

    class FakeProc:
        def __init__(self, cmd, *, env, **kwargs):
            cfg_path = Path(env['DOCSPEC_JOB_CONFIG'])
            cfg_data = json.loads(cfg_path.read_text())
            recorded.append((cmd, env['TMPDIR'], cfg_data))
            self.returncode = 0

        def communicate(self):
            return '1 passed in 0.05s\n', None

    monkeypatch.setattr(dev.subprocess, 'Popen', FakeProc)

    # 1. --fast / max_file_ms=5000 excludes slow file, isolates workspaces, and says "not a lane result".
    assert dev.test(config, 'production-offline', [], [], max_file_ms=5000, workers=2, durations=durations) == 0
    out = capsys.readouterr().out
    assert '3/4 files <= 5000 ms' in out
    assert 'omitted 1 slower file(s)' in out
    assert 'fast subset <= 5000ms (3/4 files, 2w): not a lane result' in out
    selected_in_cmds = {arg for cmd, _, _ in recorded for arg in cmd if arg.startswith('tests/')}
    assert selected_in_cmds == {'tests/test_fast_a.py', 'tests/test_fast_b.py', 'tests/test_unmeasured.py'}
    assert len({ws['workspace'] for _, _, ws in recorded}) == 2
    assert len({tmp for _, tmp, _ in recorded}) == 2
    assert all(cfg['binary'] == str((tmp_path / 'bin/docspec').resolve()) for _, _, cfg in recorded)

    # 2. Full lane across --workers 2 runs all 4 files and reports full lane (2 workers).
    recorded.clear()
    assert dev.test(config, 'production-offline', [], [], workers=2, durations=durations) == 0
    out_full = capsys.readouterr().out
    assert 'production-offline (full lane (2 workers)): exit 0' in out_full
    assert {arg for cmd, _, _ in recorded for arg in cmd if arg.startswith('tests/')} == files

    # 3. Conflicting flags fail cleanly before execution.
    with pytest.raises(ValueError, match='--shard cannot be combined'):
        dev.test(config, 'production-offline', [], [], shard=(1, 2), max_file_ms=5000)
    with pytest.raises(ValueError, match='--path cannot be combined'):
        dev.test(config, 'production-offline', ['tests/test_fast_a.py'], [], max_file_ms=5000)
    with pytest.raises(ValueError, match='--max-file-ms must be >= 1'):
        dev.test(config, 'production-offline', [], [], max_file_ms=0)


def test_pytest_session_exempts_loopback_hosts_from_proxy_without_disabling_external_proxies(monkeypatch):
    import types
    import urllib.request

    conftest_spec = importlib.util.spec_from_file_location('_root_conftest', ROOT / 'conftest.py')
    root_conftest = importlib.util.module_from_spec(conftest_spec)
    conftest_spec.loader.exec_module(root_conftest)

    proxy_vars = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')

    # Check the live pytest session invariant: only mutates NO_PROXY when a proxy env var is active.
    if any(os.environ.get(name, '').strip() for name in proxy_vars):
        for name in ('NO_PROXY', 'no_proxy'):
            raw = os.environ.get(name, '').strip()
            if raw != '*':
                hosts = {host.strip() for host in raw.split(',') if host.strip()}
                assert {'127.0.0.1', 'localhost', '::1'} <= hosts

    # Load apps/explorer_mcp/tests/conftest.py directly (stubbing explorer-mcp-only imports in root venv).
    mcp_pkg = types.ModuleType('congressional_explorer_mcp')
    mcp_release = types.ModuleType('congressional_explorer_mcp.release')
    mcp_release.encoded = mcp_release.prepare = mcp_release.literal = None
    mcp_reader = types.ModuleType('congressional_explorer_mcp.reader')
    mcp_reader.Reader = object
    monkeypatch.setitem(sys.modules, 'congressional_explorer_mcp', mcp_pkg)
    monkeypatch.setitem(sys.modules, 'congressional_explorer_mcp.release', mcp_release)
    monkeypatch.setitem(sys.modules, 'congressional_explorer_mcp.reader', mcp_reader)
    if 'duckdb' not in sys.modules:
        monkeypatch.setitem(sys.modules, 'duckdb', types.ModuleType('duckdb'))
    mcp_spec = importlib.util.spec_from_file_location('_mcp_conftest', ROOT / 'apps/explorer_mcp/tests/conftest.py')
    mcp_conftest = importlib.util.module_from_spec(mcp_spec)
    mcp_spec.loader.exec_module(mcp_conftest)

    hooks = (
        ('root', root_conftest._exempt_loopback_from_proxy),
        ('explorer_mcp', lambda: mcp_conftest.pytest_configure(None)),
    )

    for _label, apply_hook in hooks:
        # (a) Unset proxy env vars leave NO_PROXY/no_proxy untouched (neither created nor mutated).
        for var in (*proxy_vars, 'NO_PROXY', 'no_proxy'):
            monkeypatch.delenv(var, raising=False)
        apply_hook()
        assert 'NO_PROXY' not in os.environ
        assert 'no_proxy' not in os.environ
        assert urllib.request.getproxies_environment() == {}

        monkeypatch.setenv('NO_PROXY', 'internal.example')
        apply_hook()
        assert os.environ['NO_PROXY'] == 'internal.example'
        assert 'no_proxy' not in os.environ

        # (b) Wildcard NO_PROXY='*' stays exact '*' and continues bypassing external hosts.
        monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
        monkeypatch.setenv('NO_PROXY', '*')
        monkeypatch.delenv('no_proxy', raising=False)
        apply_hook()
        assert os.environ['NO_PROXY'] == '*'
        assert os.environ['no_proxy'] == '*'
        assert urllib.request.proxy_bypass_environment('example.com:443') is True
        assert urllib.request.proxy_bypass_environment('127.0.0.1:18080') is True

        # (c) Configured proxy exempts loopback while preserving caller exemptions and external proxies.
        for var in (*proxy_vars, 'NO_PROXY', 'no_proxy'):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
        monkeypatch.setenv('http_proxy', 'http://127.0.0.1:9')
        monkeypatch.setenv('NO_PROXY', 'internal.example, 127.0.0.1')
        apply_hook()
        assert os.environ['NO_PROXY'] == 'internal.example,127.0.0.1,localhost,::1'
        assert os.environ['no_proxy'] == 'internal.example,127.0.0.1,localhost,::1'
        assert urllib.request.proxy_bypass_environment('127.0.0.1:18080') is True
        assert urllib.request.proxy_bypass_environment('localhost:8080') is True
        assert urllib.request.proxy_bypass_environment('internal.example:443') is True
        assert urllib.request.proxy_bypass_environment('example.com:443') is False


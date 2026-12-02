#!/usr/bin/env python3
"""Shared local/CI prerequisites, test selection, coverage inventory and one read-only engine query."""
from __future__ import annotations

import argparse
from fnmatch import fnmatch
from hashlib import sha256
import heapq
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PIN_FILE = ROOT / 'model/docspec-runtime-pin.json'
SHARD_DURATIONS_FILE = ROOT / '.github/scripts/test-shard-durations.json'
DEFAULT_SHARD_DURATION_MS = 5_000
MIN_SHARD_DURATION_MS = 100


def declaration():
    """Load and parse the project test-suites.toml configuration."""
    return tomllib.loads((ROOT / 'test-suites.toml').read_text())


def run(command, *, timeout=15, own_group=False):
    """Run a command in the project root, owning its group when it launches children."""
    if not own_group:
        return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=timeout)

    spec = importlib.util.spec_from_file_location('dev_process_rss', ROOT / 'scripts/measure/process_rss.py')
    supervisor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(supervisor)
    with supervisor.start_owned(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException as error:
            supervisor.stop_owned(process)
            if isinstance(error, subprocess.TimeoutExpired):
                error.cmd = command
            raise
    result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    result.check_returncode()
    return result


def baseline(config, *, fetch=False):
    """Setup may fetch the exact object; test preflight only verifies local data."""
    spec = config['baseline']
    freeze = json.loads((ROOT / spec['freeze']).read_text())
    commit = spec['commit']
    if not commit.startswith(freeze['baseline_commit']):
        raise ValueError('Declared baseline commit does not match the freeze')
    try:
        run(['git', 'cat-file', '-e', commit + '^{commit}'])
    except subprocess.CalledProcessError:
        if not fetch:
            raise ValueError('Historical baseline unavailable; run python scripts/dev.py prepare-baseline before tests') from None
        run(['git', 'fetch', '--no-tags', '--depth=1', 'origin', commit], timeout=120)
    source = subprocess.run(['git', 'show', commit + ':' + spec['parser']], cwd=ROOT,
                            check=True, capture_output=True, timeout=15).stdout
    expected = freeze['development_summary']['baseline_parser_sha256']
    actual = sha256(source).hexdigest()
    if actual != expected:
        raise ValueError(f'Baseline parser hash differs: expected {expected}, got {actual}')
    # The existing worker test reads the freeze's abbreviated identity.
    if run(['git', 'rev-parse', freeze['baseline_commit'] + '^{commit}']).stdout.strip() != commit:
        raise ValueError('Frozen baseline abbreviation resolves to a different commit')
    return f'{commit} parser sha256={actual}'


def inventory(config, *, quiet=False):
    """Include untracked, nonignored tests so new files cannot evade enrollment."""
    names = run(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z']).stdout.split('\0')
    tests = {name for name in names if Path(name).match('test_*.py') or Path(name).match('*_test.py')}
    assigned = set()
    errors = []
    for name, lane in config['lanes'].items():
        covered = set()
        for root in lane['roots']:
            if not (ROOT / root).exists():
                errors.append(f'{name}: missing suite root {root}')
            covered |= {path for path in tests if path == root or path.startswith(root.rstrip('/') + '/')}
        assigned |= covered
        if not quiet:
            print(f'{name}: {len(covered)} files; {lane["purpose"]}')
        if not lane['roots'] and not all(lane.get(key) for key in ('owner', 'rationale')):
            errors.append(f'{name}: an empty/retained lane needs an owner and rationale')
    errors += [f'Unassigned test: {path}' for path in sorted(tests - assigned)]
    if errors:
        raise ValueError('\n'.join(errors))
    if not quiet:
        print(f'Inventory complete: {len(tests)} test files assigned (marker lanes may share files).')
    return tests


def shard_needs_tesseract(config, shard, *, lane_name='production-offline', durations=None):
    """Return True if the selected shard includes any test declared under [environment.tesseract]."""
    tesseract_tests = set(config['environment']['tesseract'].get('tests', ()))
    if not tesseract_tests:
        return False
    files = inventory(config, quiet=True)
    roots = config['lanes'][lane_name]['roots']
    enrolled = {
        path for path in files if any(path == root or path.startswith(root.rstrip('/') + '/') for root in roots)
    }
    missing = sorted(tesseract_tests - enrolled)
    if missing:
        raise ValueError(f'[environment.tesseract].tests names files outside {lane_name}: {", ".join(missing)}')
    selected = shard_files(files, roots, shard, durations=load_shard_durations() if durations is None else durations)
    return bool(tesseract_tests.intersection(selected))


def doctor(config, lane_name=None):
    """Verify local runtime prerequisites, Python version, native CLI dependencies, and imports."""
    errors = []
    try:
        import_timeout = int(os.environ.get('CT_PREREQUISITE_TIMEOUT_SECONDS', '15'))
    except ValueError:
        raise ValueError('CT_PREREQUISITE_TIMEOUT_SECONDS must be an integer from 1 to 120') from None
    if not 1 <= import_timeout <= 120:
        raise ValueError('CT_PREREQUISITE_TIMEOUT_SECONDS must be an integer from 1 to 120')
    version_file = config['environment']['python_version_file']
    expected_python = (ROOT / version_file).read_text().strip()
    if sys.version_info[:3] != tuple(map(int, expected_python.split('.'))):
        errors.append(f'Python {expected_python} required by {version_file}; '
                      f'got {sys.version.split()[0]}; run uv sync --locked')
    print(f'Python {sys.version.split()[0]}: {sys.executable}')

    def imported(name):
        # Import in a bounded subprocess: a broken native module cannot hang doctor.
        result = run([sys.executable, '-c',
                      'import importlib,sys; from pathlib import Path; '
                      'm=importlib.import_module(sys.argv[1]); print(Path(m.__file__).resolve())', name], timeout=import_timeout)
        print(f'{name}: {result.stdout.strip()}')
        return Path(result.stdout.strip())
    errors += checkout_errors(config, origin=imported)
    try:
        version = run([sys.executable, '-c', 'import pyarrow; print(pyarrow.__version__)'], timeout=import_timeout).stdout.strip()
        lock = tomllib.loads((ROOT / 'uv.lock').read_text())
        expected = next(package['version'] for package in lock['package'] if package['name'] == 'pyarrow')
        if version != expected:
            raise ValueError(f'expected locked {expected}, got {version}')
        print(f'PyArrow: {version}')
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        errors.append(f'PyArrow: {error}; run uv sync --locked')
    pins = {'poppler': config['environment']['poppler']['version']}
    for command, native in config['environment']['native'].items():
        remedy = native['macos_remedy' if sys.platform == 'darwin' else 'linux_remedy'].format(**pins)
        executable = shutil.which(command)
        if not executable:
            errors.append(f'Missing {command}; remedy: {remedy}')
            continue
        try:
            result = run([executable, *(arg.replace('{pid}', str(os.getpid())) for arg in native['arguments'])])
            # Same first line, stdout then stderr, that pdf_tools.reader_versions records.
            line = ((result.stdout or '') + (result.stderr or '')).splitlines()[0]
            print(f'{command}: {line}')
            if 'first_line' in native and line != (pinned := native['first_line'].format(**pins)):
                errors.append(f'{command}: reports "{line}", pinned "{pinned}"; remedy: {remedy}')
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f'{command}: {error}; remedy: {remedy}')
    lane = config['lanes'].get(lane_name, {})
    if variable := lane.get('required_binary_env'):
        binary = os.environ.get(variable)
        if not binary or not Path(binary).is_file() or not os.access(binary, os.X_OK):
            errors.append(f'{variable} must name an executable source-fetch binary for native qualification; see docs/development.md')
    if lane.get('requires_baseline'):
        try:
            print('Baseline: ' + baseline(config))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors.append(str(error))
    if errors:
        raise ValueError('\n'.join(errors))
    job_runtime(config, lane_name)
    try:
        result = run([sys.executable, '-m', 'congress_api.lake.reading_version_diagnostics'],
                     timeout=import_timeout, own_group=True)
        if result.stdout:
            print(result.stdout, end='')
    except (OSError, subprocess.SubprocessError) as error:
        print(f'WARNING: Reading version diagnostics unavailable: {error}')
    print('Doctor passed.')


def checkout_errors(config, *, origin=None):
    """Name each way this interpreter would test code from outside this checkout.

    The interpreter must be this checkout's .venv, so third-party packages follow this
    checkout's uv.lock, and each workspace import must resolve here. Cluster C
    (2026-11-01) ran main's interpreter with PYTHONPATH aimed at its worktree: the
    imports passed, and everything else came from main's environment. doctor probes
    by importing; the root conftest.py probes with find_spec, which runs no module.
    """
    errors = []
    venv = (ROOT / '.venv').resolve()
    if Path(sys.prefix).resolve() != venv:
        errors.append(f"interpreter environment {sys.prefix} is not this checkout's .venv ({venv}); "
                      'run uv sync --frozen here and use .venv/bin/python')
    for name, source in config['environment']['imports'].items():
        try:
            path = (origin or _spec_origin)(name)
            if not path.is_relative_to((ROOT / source).resolve()):
                raise ValueError(f'import resolves outside this checkout: {path}')
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            errors.append(f'{name}: {error}; run uv sync --frozen in this checkout')
    return errors


def _spec_origin(name):
    spec = importlib.util.find_spec(name)
    if spec is None or spec.origin is None:
        raise ValueError('not importable')
    return Path(spec.origin).resolve()


def job_runtime(config, lane_name, *, pin_file=PIN_FILE):
    """Verify the lane's local engine is the one this checkout pins, without executing it.

    The config's own binary_sha256 is a claim by the thing being checked; until
    2026-11-02 doctor compared the binary only with it, so a shared config moved
    branches onto engines their pins did not name. The pin decides.
    """
    variable = config['lanes'].get(lane_name, {}).get('required_job_config_env')
    if not variable:
        return None
    remedy = (f'{variable} must name an explicit pinned local runtime; write one with '
              'scripts/dev.py write-local-runtime (see docs/development.md)')
    location = os.environ.get(variable)
    if not location:
        raise ValueError(remedy)
    try:
        settings = json.loads(Path(location).read_text())
        if (not isinstance(settings, dict) or 'remote' in settings or 'credentials' in settings
                or not all(settings.get(key) for key in ('limits', 'source_revision',
                                                         'binary_sha256', 'platform', 'build_features'))):
            raise ValueError('local job pins and limits are required; remote/credentials are forbidden')
        from docspec_client import NativeDatasets, load_runtime_pin
        pin = load_runtime_pin(pin_file)
        pinned = pin['platforms'].get(settings['platform'], {}).get('sha256', 'none')
        if (settings['source_revision'], settings['binary_sha256']) != (pin['source_revision'], pinned):
            raise ValueError(f"it names engine {settings['source_revision'][:8]}/{settings['binary_sha256'][:12]} "
                             f"but this checkout pins {pin['source_revision'][:8]}/{pinned[:12]} "
                             f"for {settings['platform']}")
        with NativeDatasets.from_config(location) as native:
            if native.limits is None or not native.limits.is_file():
                raise ValueError('configured limits file is unavailable')
            native.verify_runtime(pin_file=pin_file)
    except (OSError, ValueError, TypeError) as error:
        raise ValueError(f'{remedy}: {error}') from None
    return location


def table_sources(pairs):
    """NAME=PATH pairs: a Parquet file, or a .json file holding one exact table pin on this machine.

    A pin on the object store (every production lake pin) is refused here: reading it needs the
    remote runtime and its credentials, which `query` never opens."""
    from urllib.parse import urlsplit
    sources = {}
    for pair in pairs:
        name, separator, path = pair.partition('=')
        if not (name and separator and path) or name in sources:
            raise ValueError(f'--table {pair}: expected NAME=PATH, each NAME once')
        if Path(path).suffix != '.json':
            sources[name] = path
            continue
        pin = json.loads(Path(path).read_text())
        location = pin.get('metadata_location') if isinstance(pin, dict) else None
        if not isinstance(location, str) or urlsplit(location).scheme not in ('', 'file'):
            raise ValueError(f'{name}: {path} pins no table on this machine ({location}); a lake table on the '
                             'object store needs the remote runtime and its credentials, which query never opens')
        sources[name] = pin
    return sources


def query(config, sql, pairs, *, explain=False, analyze=False, as_json=False, memory_gib=None, work=None):
    """Run one read-only statement on this checkout's local runtime and print its rows, or its plans.

    The runtime is the one the offline lane tests with (DOCSPEC_JOB_CONFIG), verified against this
    checkout's pin and refused if it names a remote or credentials, before anything is loaded. Rows
    print in the statement's column order; a statement naming one column twice is refused before
    execution by the engine (invalid_sql, provenance.query_result). TERM (how the watchdog stops a
    job) exits through the query's cleanup, so its temporary folder goes with it."""
    import csv
    import signal
    sources = table_sources(pairs)
    location = job_runtime(config, 'production-offline')
    from docspec_client import NativeDatasets
    from congress_api.retention import provenance
    options = dict(work=work) if memory_gib is None else dict(work=work, memory_bytes=int(memory_gib * 2**30))
    stop = signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(128 + number))
    try:
        with NativeDatasets.from_config(location) as engine:
            if explain:
                result = provenance.explain(engine, sql, sources, analyze=analyze, **options)
            else:
                columns, result = provenance.query_result(engine, sql, sources, **options)
    finally:
        signal.signal(signal.SIGTERM, stop)
    if as_json:
        print(json.dumps(result, indent=1))
    elif explain:
        for kind, plan in result.items():
            print(kind, plan, sep='\n')
    else:
        writer = csv.writer(sys.stdout, dialect='excel-tab', lineterminator='\n')
        writer.writerows([columns, *([cell(row[name]) for name in columns] for row in result)])
        print(f'{len(result)} rows', file=sys.stderr)


def cell(value):
    """One value of the engine's JSON as tab-separated text: text as it is, NULL, anything else as JSON."""
    return value if isinstance(value, str) else 'NULL' if value is None else json.dumps(value)


def host_platform():
    """Name this host in the committed runtime pin's platform vocabulary."""
    import platform
    machine = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'amd64', 'amd64': 'amd64'}.get(platform.machine().lower())
    system = {'darwin': 'darwin', 'linux': 'linux'}.get(sys.platform)
    if machine is None or system is None:
        raise ValueError(f'No runtime pin vocabulary for {sys.platform}/{platform.machine()}; pass --platform')
    return f'{system}-{machine}'


def shared_cache():
    """The main checkout's .cache (beside git's common directory): every worktree of this
    clone sees it, and pruning a worktree never deletes it (a prune took frozen inputs on
    2026-11-02). Durable data, the runtime store and watchdog state live here."""
    common = run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir']).stdout.strip()
    return Path(common).parent / '.cache'


def runtime_store():
    """Engine binaries shared by every worktree of this clone, one read-only file per digest.

    Layout <store>/<platform>/<sha256>/docspec. An entry is written once and never
    replaced: a new engine gets a new address, so a running job's binary cannot change
    under it (an in-place swap broke running jobs on 2026-11-02).
    """
    if location := os.environ.get('DOCSPEC_RUNTIME_STORE'):
        return Path(location)
    return shared_cache() / 'docspec-runtime'


def install_runtime(binary, digest, platform, store):
    """Return the store path for a pinned digest, copying binary there once if absent."""
    target = Path(store) / platform / digest / 'docspec'
    if target.exists():
        with target.open('rb') as source:
            if (actual := stream_sha256(source)) != digest:
                raise ValueError(f'{target} holds other bytes than its address ({actual[:12]}); '
                                 'it is left as found for inspection')
        return target
    if binary is None:
        raise ValueError(f'engine {digest[:12]} for {platform} is not in the runtime store {store}; '
                         'pass --binary once to add it')
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f'.docspec.{os.getpid()}')
    try:
        with Path(binary).open('rb') as source, staged.open('xb') as copy:
            actual = stream_sha256(source, copy)
        if actual != digest:
            raise ValueError(f'{binary} has SHA-256 {actual[:12]} but this checkout pins {digest[:12]} for {platform}')
        staged.chmod(0o555)
        os.link(staged, target)  # Never replaces: a concurrent install of the same digest wins once.
    except FileExistsError:
        pass
    finally:
        staged.unlink(missing_ok=True)
    return install_runtime(None, digest, platform, store)


def stream_sha256(source, copy=None):
    """SHA-256 of a stream in one pass, optionally copying it."""
    digest = sha256()
    while chunk := source.read(1 << 20):
        digest.update(chunk)
        if copy is not None:
            copy.write(chunk)
    return digest.hexdigest()


def write_local_runtime(*, binary=None, limits, out, workspace=None, platform=None, pin_file=PIN_FILE, store=None):
    """Write a local-only DOCSPEC_JOB_CONFIG naming the engine this checkout pins.

    The pins come from model/docspec-runtime-pin.json, never from the binary, so a
    stale or rebuilt engine is refused instead of being described. The config names
    the engine's content-addressed store path, copied there from --binary on first
    use. Paths are absolute; remote and credentials are never written.
    """
    from docspec_client import NativeDatasets, load_runtime_pin, runtime_pin_digest
    pin = load_runtime_pin(pin_file)
    platform = platform or host_platform()
    digest = runtime_pin_digest(platform, pin_path=pin_file)
    binary = install_runtime(binary, digest, platform, runtime_store() if store is None else store)
    limits, out = Path(limits).resolve(), Path(out).resolve()
    values = json.loads(limits.read_text())
    if (not isinstance(values, dict) or not values
            or any(type(value) is not int or value <= 0 for value in values.values())):
        raise ValueError(f'{limits} must hold positive integer engine limits')
    settings = dict(version=1, binary=str(binary.resolve()), limits=str(limits),
                    workspace=str(Path(workspace).resolve() if workspace else out.parent / 'workspace'),
                    source_revision=pin['source_revision'], platform=platform,
                    build_features=pin['build_features'], required_capabilities=pin['required_capabilities'],
                    binary_sha256=digest)
    out.parent.mkdir(parents=True, exist_ok=True)
    staged = out.with_name(f'.{out.name}.{os.getpid()}')
    try:
        staged.write_text(json.dumps(settings, indent=1) + '\n')
        with NativeDatasets.from_config(staged) as native:
            native.verify_runtime(pin_file=pin_file)
        os.replace(staged, out)
    finally:
        staged.unlink(missing_ok=True)
    return out


ENVIRONMENTS = {'.venv', 'node_modules', '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache'}
BUILD_OUTPUTS = {'build', 'dist', 'target', '.astro'}


def _disposable(relative):
    """Rebuildable: an environment or cache at any depth, build output only directly under a
    package or app root (packages/<name>/dist, apps/site/dist), and this tree's local runtime.
    A build-named directory elsewhere (output/c-probe/build/) may hold data, so it blocks."""
    parts = Path(relative).parts
    return (any(part in ENVIRONMENTS or part.endswith('.egg-info') for part in parts)
            or (len(parts) > 2 and parts[0] in ('packages', 'apps') and parts[2] in BUILD_OUTPUTS)
            or parts[:2] == ('.cache', 'local-runtime'))


def worktree_blockers(path, *, repo=ROOT, discard=()):
    """Name what removing a linked worktree would lose or break; an empty list means none.

    `git worktree remove` deletes ignored files without a word. On 2026-11-02 a prune
    took cluster C's ignored output/c-probe/, the frozen v21 inputs impl-f's builds read.
    Rebuildable environments and caches go; any other ignored file, local change, or
    process working in or reading from the tree blocks, unless named by --discard.
    """
    path = Path(path).resolve()
    listing = subprocess.run(['git', '-C', str(repo), 'worktree', 'list', '--porcelain'],
                             check=True, capture_output=True, text=True).stdout
    trees = [Path(line.split(' ', 1)[1]).resolve() for line in listing.splitlines() if line.startswith('worktree ')]
    if path not in trees[1:]:
        raise ValueError(f'{path} is not a linked worktree of {repo}')
    status = subprocess.run(['git', '-C', str(path), 'status', '--porcelain', '--ignored', '-z'],
                            check=True, capture_output=True, text=True).stdout
    blockers = []
    for entry in filter(None, status.split('\0')):
        code, relative = entry[:2], entry[3:]
        if code != '!!':
            blockers.append(f'uncommitted: {relative}')
            continue
        candidates = [relative.rstrip('/')]
        if relative.endswith('/'):  # A collapsed ignored directory: judge what it holds.
            candidates = []
            for directory, names, files in os.walk(path / relative):
                names[:] = [name for name in names
                            if not _disposable((Path(directory) / name).relative_to(path))]
                candidates += [(Path(directory) / name).relative_to(path).as_posix() for name in files]
        for name in candidates:
            if not _disposable(name) and not any(fnmatch(name, pattern) for pattern in discard):
                blockers.append(f'ignored data: {name}')
    opened = subprocess.run(['lsof', '-n', '-w', '-Fpn'], capture_output=True, text=True).stdout
    pid = None
    for line in opened.splitlines():
        if line.startswith('p'):
            pid = line[1:]
        elif line.startswith('n') and (line[1:] == str(path) or line[1:].startswith(f'{path}/')) and pid != str(os.getpid()):
            blockers.append(f'in use by process {pid}: {line[1:]}')
    return list(dict.fromkeys(blockers))


def prune_worktree(path, *, repo=ROOT, discard=(), execute=False):
    """Remove a linked worktree only when nothing it holds is still needed."""
    if blockers := worktree_blockers(path, repo=repo, discard=discard):
        raise ValueError('Refusing to remove ' + str(path) + ':\n' + '\n'.join(blockers[:50])
                         + (f'\n... {len(blockers) - 50} more' if len(blockers) > 50 else '')
                         + '\nMove durable data to <main checkout>/.cache/archive-release/, or name it with --discard.')
    if execute:
        subprocess.run(['git', '-C', str(repo), 'worktree', 'remove', str(path)], check=True)
    return Path(path)


def parse_shard(value):
    """Parse a one-based INDEX/COUNT without starting prerequisites or tests."""
    try:
        index, count = map(int, value.split('/'))
        if not 1 <= index <= count:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError('shard must be INDEX/COUNT with 1 <= INDEX <= COUNT') from None
    return index, count


def _validate_shard_durations(durations):
    if not isinstance(durations, dict):
        raise ValueError('shard durations must be a JSON object mapping test paths to positive integer ms')
    for key, value in durations.items():
        if (not isinstance(key, str) or not key.endswith('.py')
                or isinstance(value, bool) or not isinstance(value, int) or value <= 0):
            raise ValueError(f'invalid shard duration entry {key!r}: {value!r}')
    return durations


def load_shard_durations(source=SHARD_DURATIONS_FILE):
    """Load per-file durations in integer milliseconds for deterministic LPT sharding."""
    return _validate_shard_durations(json.loads(Path(source).read_text()))


def junit_shard_durations(xml_paths, files):
    """Extract per-file integer-ms timings from passing pytest JUnit XMLs, overlaying runs in order."""
    by_dotted = {item[:-3].replace('/', '.'): item for item in files if item.endswith('.py')}
    measured = {}
    for xml_path in xml_paths:
        try:
            root = ET.parse(xml_path).getroot()
        except ET.ParseError as error:
            raise ValueError(f'malformed JUnit XML in {xml_path}: {error}') from None
        if root.tag not in {'testsuite', 'testsuites'}:
            raise ValueError(f'expected JUnit testsuite root in {xml_path}, got {root.tag!r}')
        cases = list(root.iter('testcase'))
        if not cases:
            raise ValueError(f'JUnit file {xml_path} contains no testcase entries')
        totals = {}
        for case in cases:
            if case.find('failure') is not None or case.find('error') is not None:
                raise ValueError(f'refusing JUnit timings from failed or errored testcase in {xml_path}')
            classname = case.attrib.get('classname', '')
            if not classname and case.find('skipped') is not None:
                classname = case.attrib.get('name', '')
            parts = classname.split('.') if classname else []
            matched = next((by_dotted[cand] for k in range(len(parts), 0, -1)
                            if (cand := '.'.join(parts[:k])) in by_dotted), None)
            if matched is None:
                raise ValueError(f'unmapped JUnit classname {classname!r} in {xml_path}')
            seconds = float(case.attrib.get('time', '0') or 0.0)
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError(f'invalid JUnit testcase time {seconds!r} for {classname!r} in {xml_path}')
            totals[matched] = totals.get(matched, 0.0) + seconds
        for matched, seconds in totals.items():
            measured[matched] = max(MIN_SHARD_DURATION_MS, round(seconds * 1_000))
    return dict(sorted(measured.items()))


def _partition_lpt(candidates, count, table):
    """Partition candidates across count disjoint buckets by greedy longest-first duration."""
    ordered = sorted(candidates, key=lambda item: (-table.get(item, DEFAULT_SHARD_DURATION_MS), item))
    buckets = [[] for _ in range(count)]
    heap = [(0, 0, i) for i in range(count)]
    for item in ordered:
        load, size, target = heapq.heappop(heap)
        buckets[target].append(item)
        heapq.heappush(heap, (load + table.get(item, DEFAULT_SHARD_DURATION_MS), size + 1, target))
    return [sorted(bucket) for bucket in buckets]


def shard_files(files, roots, shard, *, durations=None):
    """Partition T enrolled files across K shards by greedy longest-first duration in O(T log T)."""
    index, count = shard
    if not 1 <= index <= count:
        raise ValueError('shard must satisfy 1 <= INDEX <= COUNT')
    table = load_shard_durations() if durations is None else _validate_shard_durations(durations)
    candidates = {item for item in files if any(
        item == root or item.startswith(root.rstrip('/') + '/') for root in roots)}
    buckets = _partition_lpt(candidates, count, table)
    selected = buckets[index - 1]
    if not selected:
        raise ValueError(f'shard {index}/{count} is empty; no tests were started')
    return selected


def _write_isolated_job_config(job_config_path, worker_dir):
    """Create a per-worker DOCSPEC_JOB_CONFIG pointing to an isolated workspace."""
    src = Path(job_config_path)
    base = src.parent
    settings = json.loads(src.read_text())
    if 'binary' in settings:
        settings['binary'] = str((base / settings['binary']).resolve())
    if 'limits' in settings:
        settings['limits'] = str((base / settings['limits']).resolve())
    settings['workspace'] = str(worker_dir / 'workspace')
    out = worker_dir / 'runtime.json'
    out.write_text(json.dumps(settings, indent=1) + '\n')
    return out


def _run_parallel_workers(base_command, buckets, job_env_var, job_config_path):
    """Execute disjoint test buckets concurrently with isolated tmp, cache, and docspec workspace."""
    import concurrent.futures
    import signal
    import tempfile
    import time

    total_workers = len(buckets)
    failures = []
    procs = {}
    t_start = time.monotonic()

    def _run_one(idx, bucket, temp_root):
        wdir = temp_root / f'w{idx}'
        (wdir / 'tmp').mkdir(parents=True)
        (wdir / 'cache').mkdir()
        env = dict(os.environ, TMPDIR=str(wdir / 'tmp'))
        if job_env_var and job_config_path:
            env[job_env_var] = str(_write_isolated_job_config(job_config_path, wdir))
        cmd = [*base_command, '-o', f'cache_dir={wdir / "cache"}', *bucket]
        t0 = time.monotonic()
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        procs[idx] = proc
        try:
            out, _ = proc.communicate()
        finally:
            procs.pop(idx, None)
        return idx, proc.returncode, time.monotonic() - t0, len(bucket), out or ''

    with tempfile.TemporaryDirectory(prefix='ct-dev-workers-') as tmp_name:
        temp_root = Path(tmp_name)
        prev_term = signal.signal(signal.SIGTERM, lambda num, frame: sys.exit(128 + num))
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=total_workers) as pool:
                futs = [pool.submit(_run_one, i, bucket, temp_root) for i, bucket in enumerate(buckets, 1)]
                for fut in concurrent.futures.as_completed(futs):
                    idx, rc, elapsed, n_files, out = fut.result()
                    lines = [line.strip() for line in out.splitlines() if line.strip()]
                    tail = next((l for l in reversed(lines) if 'passed' in l or 'failed' in l or 'error' in l),
                                lines[-1] if lines else f'exit {rc}')
                    print(f'  [worker {idx}/{total_workers}] {n_files} files in {elapsed:.1f}s (exit {rc}): {tail}',
                          flush=True)
                    if rc != 0:
                        failures.append((idx, rc, out))
        except BaseException:
            for proc in list(procs.values()):
                with suppress(OSError):
                    proc.terminate()
            for proc in list(procs.values()):
                try:
                    proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    with suppress(OSError):
                        proc.kill()
            raise
        finally:
            signal.signal(signal.SIGTERM, prev_term)

    if failures:
        for idx, rc, out in sorted(failures):
            print(f'\n=== worker {idx}/{total_workers} failed (exit {rc}) ===\n{out}', flush=True)
        print(f'Parallel run finished in {time.monotonic() - t_start:.1f}s with {len(failures)} failing worker(s).',
              flush=True)
        return 1
    print(f'Parallel run finished in {time.monotonic() - t_start:.1f}s across {total_workers} worker(s).',
          flush=True)
    return 0


def test(config, name, paths, pytest_args, *, shard=None, workers=None, max_file_ms=None, durations=None):
    """Execute pytest against the selected test lane with environment tripwires."""
    lane = config['lanes'][name]
    if not lane['roots']:
        raise ValueError(f'{name}: {lane["rationale"]} Requirements: {lane["requirements"]}')
    if shard is not None and paths:
        raise ValueError('--path and --shard cannot be combined')
    if workers is not None and workers < 1:
        raise ValueError('--workers must be >= 1')
    if max_file_ms is not None and max_file_ms < 1:
        raise ValueError('--max-file-ms must be >= 1')
    if shard is not None and (max_file_ms is not None or (workers is not None and workers > 1)):
        raise ValueError('--shard cannot be combined with --fast, --max-file-ms, or --workers > 1')
    if paths and (max_file_ms is not None or (workers is not None and workers > 1)):
        raise ValueError('--path cannot be combined with --fast, --max-file-ms, or --workers > 1')
    if lane.get('runner') and (max_file_ms is not None or (workers is not None and workers > 1)):
        raise ValueError(f'{name} uses a dedicated runner and does not support --fast, --max-file-ms, or --workers')

    files = inventory(config)
    use_pool = max_file_ms is not None or (workers is not None and workers > 1)
    if shard is not None:
        selected = shard_files(files, lane['roots'], shard, durations=durations)
    elif use_pool:
        selected = lane['roots']
    else:
        selected = paths or lane['roots']

    for path in selected:
        resolved = (ROOT / path.split('::', 1)[0]).resolve()
        if not any(resolved == (ROOT / root).resolve() or resolved.is_relative_to((ROOT / root).resolve())
                   for root in lane['roots']):
            raise ValueError(f'{path} is outside the {name} suite roots')
    if runner := lane.get('runner'):
        scope = run_scope(files, lane['roots'], paths, pytest_args, shard)
        paths = [str(ROOT / path) for path in selected]
        code = subprocess.run([str(ROOT / runner[0]), str(ROOT / runner[1]), *runner[2:], *paths, *pytest_args], cwd=ROOT).returncode
        print(f'{name} ({scope}): exit {code}', flush=True)
        return code
    doctor(config, name)

    table = None
    candidates = None
    pool_items = None
    if use_pool:
        candidates = sorted(item for item in files if any(
            item == root or item.startswith(root.rstrip('/') + '/') for root in lane['roots']))
        table = load_shard_durations() if durations is None else _validate_shard_durations(durations)
        if max_file_ms is not None:
            selected = [item for item in candidates if table.get(item, DEFAULT_SHARD_DURATION_MS) <= max_file_ms]
            if not selected:
                raise ValueError(f'no {name} test files matched duration <= {max_file_ms} ms')
            pool_items = selected
        else:
            pool_items = candidates
        eff_workers = min(workers, len(pool_items)) if (workers is not None and workers > 1) else 1
        if eff_workers == 1:
            selected = pool_items
    else:
        eff_workers = 1

    base_command = [sys.executable]
    if lane['offline']:
        base_command += [str(ROOT / '.github/scripts/offline-python.py')]
    base_command += ['-m', 'pytest', '-c', str(ROOT / 'pytest.ini'), '-q']
    if marker := lane.get('marker'):
        base_command += ['-m', marker]

    base_scope = run_scope(files, lane['roots'], paths, pytest_args, shard)
    if max_file_ms is not None:
        est_s = sum(table.get(item, DEFAULT_SHARD_DURATION_MS) for item in selected) / 1_000
        print(f'Fast subset ({name}): {len(selected)}/{len(candidates)} files <= {max_file_ms} ms '
              f'(est. {est_s:.1f}s single-threaded) across {eff_workers} worker(s); '
              f'omitted {len(candidates) - len(selected)} slower file(s).', flush=True)
        scope = f'fast subset <= {max_file_ms}ms ({len(selected)}/{len(candidates)} files, {eff_workers}w): not a lane result'
    elif eff_workers > 1:
        scope = f'{base_scope} ({eff_workers} workers)'
    else:
        scope = base_scope

    print(f'Running {name}: {lane["purpose"]}', flush=True)
    if eff_workers > 1:
        buckets = _partition_lpt(pool_items, eff_workers, table)
        job_env_var = lane.get('required_job_config_env')
        job_config_path = os.environ.get(job_env_var) if job_env_var else None
        code = _run_parallel_workers([*base_command, *pytest_args], buckets, job_env_var, job_config_path)
    else:
        code = subprocess.run([*base_command, *selected, *pytest_args], cwd=ROOT).returncode
    if name == 'native-loopback':
        print('Native qualification requires reviewing the -ra summary: skipped checks are unqualified.', flush=True)
    print(f'{name} ({scope}): exit {code}', flush=True)
    return code


def run_scope(files, roots, paths, pytest_args, shard):
    """Say whether a run is the whole lane, so a partial pass is never reported as one.

    Cluster C (2026-11-01) reported 724 passing tests from --path runs; the 63
    failures found at merge were all in lane files it never ran.
    """
    def under(path, prefixes):
        return any(path == prefix or path.startswith(prefix.rstrip('/') + '/') for prefix in prefixes)
    lane_files = {path for path in files if under(path, roots)}
    narrowed = {'-k', '--deselect', '--lf', '--last-failed', '--sw', '--stepwise'} & set(pytest_args)
    if shard is not None:
        return f'shard {shard[0]}/{shard[1]}' + ('; narrowed, not a lane result' if narrowed else '')
    if paths:
        chosen = {path for path in lane_files if under(path, [p.split('::', 1)[0] for p in paths])}
        return f'partial: {len(chosen)} of {len(lane_files)} lane files; not a lane result'
    return f'partial: {" ".join(sorted(narrowed))} narrowed; not a lane result' if narrowed else 'full lane'


def clean_proof_work(work, *, dry_run):
    """Retire only the compatibility proof's disposable lock attestation tree."""
    from congress_api.lake.compatible_proof import attestation_lock

    if work.is_symlink():
        raise ValueError('Expected the original compatibility proof work directory')
    work = work.resolve()
    target = work / 'lock-attestation'
    with attestation_lock(work):
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError('Expected a private compatibility proof attestation directory')
        if not target.exists():
            print(f'No disposable attestation scratch in {work}')
            return
        action = '[DRY-RUN] Would remove' if dry_run else 'Removing'
        print(f'{action}: {target}')
        if not dry_run:
            shutil.rmtree(target)


def clean_nightly_spill(*, dry_run):
    import runpy
    nightly = runpy.run_path(str(ROOT / 'scripts/nightly_publish.py'))
    print(json.dumps(nightly['clean_native_spill'](nightly['main_checkout'](ROOT), execute=not dry_run), indent=2))


def clean(*, dry_run=True):
    """Scan and reclaim stale build directories, egg-info, and bytecode caches."""
    targets = []
    # Find build/ and *.egg-info in packages and apps (excluding cargo target/ and node_modules/)
    for parent in [ROOT / 'packages', ROOT / 'apps']:
        if parent.exists():
            for p in parent.rglob('build'):
                if p.is_dir() and 'target' not in p.parts and 'node_modules' not in p.parts:
                    targets.append(p)
            for p in parent.rglob('*.egg-info'):
                if p.is_dir():
                    targets.append(p)
    # Find __pycache__ and .pytest_cache (excluding .venv, node_modules, output, and .cache)
    for p in ROOT.rglob('__pycache__'):
        if p.is_dir() and not any(part in p.parts for part in ('.venv', 'node_modules', 'output', '.cache')):
            targets.append(p)
    pytest_cache = ROOT / '.pytest_cache'
    if pytest_cache.is_dir():
        targets.append(pytest_cache)

    total_bytes = 0
    for target in sorted(set(targets)):
        size = 0
        if target.is_dir():
            for f in target.rglob('*'):
                if f.is_file():
                    size += f.stat().st_size
        elif target.is_file():
            size = target.stat().st_size
        total_bytes += size
        action_prefix = '[DRY-RUN] Would remove' if dry_run else 'Removing'
        try:
            rel = target.relative_to(ROOT)
        except ValueError:
            rel = target
        print(f'{action_prefix}: {rel} ({size:,} bytes)')
        if not dry_run:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()

    # Report cache/output retention status without deleting them
    cache_dir = ROOT / '.cache'
    output_dir = ROOT / 'output'
    print('\n--- Cache & Output Retention Status ---')
    if cache_dir.exists():
        print('Preserving .cache/ (retention rule: data preservation active)')
    if output_dir.exists():
        print('Preserving output/ (retention rule: data preservation active)')
    print(f'Total reclaimable space in scanned targets: {total_bytes:,} bytes')
    if dry_run:
        print('Dry-run complete. No files were deleted. Pass --execute to remove scanned build artifacts.')


def main(argv=None):
    """Main CLI entrypoint for scripts/dev.py."""
    config = declaration()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    check = sub.add_parser('doctor')
    check.add_argument('--lane', choices=config['lanes'])
    chk = sub.add_parser('check', help='Run doctor environment checks followed by test inventory')
    chk.add_argument('--lane', choices=config['lanes'])
    sub.add_parser('inventory')
    local = sub.add_parser('write-local-runtime',
                           help='Write a local-only DOCSPEC_JOB_CONFIG for a binary matching the committed runtime pin')
    local.add_argument('--binary', type=Path,
                       help='Engine to add to the runtime store once (default: the pinned engine already there)')
    local.add_argument('--limits', type=Path, required=True)
    local.add_argument('--out', type=Path, required=True)
    local.add_argument('--workspace', type=Path, help='Engine workspace (default: <out dir>/workspace)')
    local.add_argument('--platform', help='Pinned platform key (default: this host)')
    prune = sub.add_parser('prune-worktree', help='Remove a linked worktree only if no ignored data or running process needs it')
    prune.add_argument('path', type=Path)
    prune.add_argument('--discard', action='append', default=[], metavar='GLOB',
                       help='Ignored files (relative glob) that may be deleted with the worktree (repeatable)')
    prune.add_argument('--execute', action='store_true', help='Remove it (default: report blockers only)')
    sub.add_parser('prepare-baseline', help='Fetch only the exact historical parser commit when absent, then verify its hash')
    clean_p = sub.add_parser('clean', help='Scan and reclaim stale build, egg-info, and cache artifacts')
    clean_p.add_argument('--execute', action='store_true', help='Execute deletion of stale artifacts (default is dry-run)')
    clean_p.add_argument('--dry-run', action='store_true', default=True, help='Simulate cleanup without deleting (default)')
    clean_p.add_argument('--proof-work', type=Path,
                         help='Inspect only disposable attestation scratch in this compatibility proof work directory')
    clean_p.add_argument('--nightly-spill', action='store_true',
                         help='Inspect only declared native spill in the locked nightly candidate')
    ask = sub.add_parser('query', help='Run one read-only engine statement on named Parquet files or local table pins',
                         description='Rows print tab-separated in the statement\'s column order. Name every column '
                                     'once: the engine keeps only the last of two columns of one name, so such a '
                                     'statement is refused (SELECT k.sha, c.sha, or SELECT * over a join).')
    ask.add_argument('sql', nargs='?', help='The statement (or --file)')
    ask.add_argument('--file', type=Path, help='Read the statement from this SQL file')
    ask.add_argument('--table', action='append', default=[], metavar='NAME=PATH',
                     help='Bind NAME to a Parquet file, or to the exact table pin a .json file holds (repeatable)')
    ask.add_argument('--explain', action='store_true', help='Print the logical and physical plans; nothing is run')
    ask.add_argument('--analyze', action='store_true', help='With --explain: run it and print the plan with metrics')
    ask.add_argument('--json', action='store_true', help="Print the engine's JSON instead of tab-separated rows")
    ask.add_argument('--memory-gib', type=float, help='Engine memory for the query (default 2; never above the runtime)')
    ask.add_argument('--work', type=Path,
                     help='Keep the job in this new or empty folder (job.json, engine.log, result.json, '
                          'and limits.json when a limit was lowered)')
    tests = sub.add_parser('test')
    tests.add_argument('lane', choices=config['lanes'], nargs='?', default='production-offline')
    tests.add_argument('--path', action='append', default=[], help='Restrict to a path or node within this lane (repeatable)')
    tests.add_argument('--shard', type=parse_shard, metavar='INDEX/COUNT',
                       help='Run one disjoint partition of the full lane (one-based; cannot combine with --path)')
    tests.add_argument('--fast', action='store_true',
                       help='Fast smoke subset (<= 5000 ms files in test-shard-durations.json across parallel workers; not a full lane result)')
    tests.add_argument('--max-file-ms', type=int, default=None, metavar='MS',
                       help='Run only lane files with recorded duration <= MS (not a full lane result)')
    tests.add_argument('--workers', '-j', type=int, default=None, metavar='N',
                       help='Run disjoint LPT partitions in N parallel worker processes')
    refresh = sub.add_parser('refresh-shard-durations',
                             help='Update .github/scripts/test-shard-durations.json from full-shard passing production-offline JUnit XMLs')
    refresh.add_argument('xml', nargs='+', type=Path,
                         help='Passing full-shard/full-file production-offline JUnit XML files in chronological order (never -k or ::node slices)')
    refresh.add_argument('--merge', action='store_true',
                         help='Keep existing enrolled production-offline entries not present in the supplied XML files')
    refresh.add_argument('--out', type=Path, default=SHARD_DURATIONS_FILE)
    tess_shard = sub.add_parser('shard-needs-tesseract',
                                help='Print true or false depending on whether a shard includes declared Tesseract OCR tests')
    tess_shard.add_argument('lane', choices=config['lanes'], nargs='?', default='production-offline')
    tess_shard.add_argument('--shard', type=parse_shard, required=True, metavar='INDEX/COUNT')
    values = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if '--' in values:
        split = values.index('--')
        values, extra = values[:split], values[split + 1:]
    args = parser.parse_args(values)
    try:
        if args.command == 'doctor':
            doctor(config, args.lane)
        elif args.command == 'inventory':
            inventory(config)
        elif args.command == 'prune-worktree':
            prune_worktree(args.path, discard=args.discard, execute=args.execute)
            print(('Removed ' if args.execute else 'Nothing blocks removing ') + str(args.path))
        elif args.command == 'write-local-runtime':
            out = write_local_runtime(binary=args.binary, limits=args.limits, out=args.out,
                                      workspace=args.workspace, platform=args.platform)
            print(f'export DOCSPEC_JOB_CONFIG={out}')
        elif args.command == 'check':
            doctor(config, getattr(args, 'lane', None))
            inventory(config)
        elif args.command == 'clean':
            is_dry_run = not getattr(args, 'execute', False)
            if args.proof_work is not None and args.nightly_spill:
                raise ValueError('Choose one scoped cleanup target')
            if args.nightly_spill:
                clean_nightly_spill(dry_run=is_dry_run)
            elif args.proof_work is None:
                clean(dry_run=is_dry_run)
            else:
                clean_proof_work(args.proof_work, dry_run=is_dry_run)
        elif args.command == 'prepare-baseline':
            print('Baseline verified: ' + baseline(config, fetch=True))
        elif args.command == 'query':
            if (args.sql is None) == (args.file is None):
                raise ValueError('Give the statement as an argument or with --file, not both')
            if args.analyze and not args.explain:
                raise ValueError('--analyze goes with --explain')
            query(config, args.sql if args.file is None else args.file.read_text(), args.table, explain=args.explain,
                  analyze=args.analyze, as_json=args.json, memory_gib=args.memory_gib, work=args.work)
        elif args.command == 'refresh-shard-durations':
            lane_roots = config['lanes']['production-offline']['roots']
            enrolled = {item for item in inventory(config) if any(
                item == root or item.startswith(root.rstrip('/') + '/') for root in lane_roots)}
            existing = {k: v for k, v in load_shard_durations(args.out).items() if k in enrolled} if (
                args.merge and args.out.exists()) else {}
            updated = dict(sorted({**existing, **junit_shard_durations(args.xml, enrolled)}.items()))
            args.out.write_text(json.dumps(updated, indent=2, sort_keys=True) + '\n')
            print(f'Wrote {len(updated)} durations to {args.out}')
        elif args.command == 'shard-needs-tesseract':
            print('true' if shard_needs_tesseract(config, args.shard, lane_name=args.lane) else 'false')
        else:
            if args.fast or args.workers is not None or args.max_file_ms is not None:
                eff_max_ms = 5_000 if (args.fast and args.max_file_ms is None) else args.max_file_ms
                eff_workers = min(8, max(1, os.cpu_count() or 4)) if (args.fast and args.workers is None) else args.workers
                return test(config, args.lane, args.path, extra, shard=args.shard,
                            workers=eff_workers, max_file_ms=eff_max_ms)
            return test(config, args.lane, args.path, extra, shard=args.shard)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

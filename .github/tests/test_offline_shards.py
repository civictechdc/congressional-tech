"""CI partitions the complete lane; every shard keeps its original checks."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('sharded_development_tools', ROOT / 'scripts/dev.py')
dev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev)


def test_shards_cover_every_enrolled_file_once_in_stable_order():
    files = {f'tests/test_case_{i:03}.py' for i in range(47)} | {
        'packages/example/tests/test_nested.py', 'elsewhere/test_not_in_lane.py'}
    roots = ['tests', 'packages/example/tests']
    parts = [dev.shard_files(files, roots, (i, 6)) for i in range(1, 7)]
    expected = files - {'elsewhere/test_not_in_lane.py'}
    assert set().union(*map(set, parts)) == expected
    assert sum(map(len, parts)) == len(expected)
    assert max(map(len, parts)) - min(map(len, parts)) <= 1
    assert parts == [dev.shard_files(reversed(sorted(files)), roots, (i, 6)) for i in range(1, 7)]


def test_cli_passes_valid_shard_and_pytest_arguments_to_the_same_runner(monkeypatch):
    calls = []
    def execute(config, name, paths, extra, **options):
        calls.append((name, paths, extra, options))
        return 17
    monkeypatch.setattr(dev, 'test', execute)
    assert dev.main(['test', 'production-offline', '--shard', '2/6', '--', '--collect-only']) == 17
    assert calls == [('production-offline', [], ['--collect-only'], {'shard': (2, 6)})]


@pytest.mark.parametrize('value', ['0/6', '7/6', '1/0', 'one/6', '1', '1/2/3', '-1/6'])
def test_invalid_shard_refuses_before_inventory_or_runtime(monkeypatch, value):
    monkeypatch.setattr(dev, 'inventory', lambda *_: pytest.fail('inventory started'))
    monkeypatch.setattr(dev, 'doctor', lambda *_: pytest.fail('runtime started'))
    with pytest.raises(SystemExit) as error:
        dev.main(['test', 'production-offline', '--shard', value])
    assert error.value.code == 2


def test_empty_shard_refuses_instead_of_collecting_the_default_suite():
    with pytest.raises(ValueError, match='empty'):
        dev.shard_files({'tests/test_one.py'}, ['tests'], (2, 2))


def test_explicit_path_and_shard_cannot_silently_change_the_partition(monkeypatch):
    monkeypatch.setattr(dev, 'inventory', lambda *_: pytest.fail('inventory started'))
    monkeypatch.setattr(dev, 'doctor', lambda *_: pytest.fail('runtime started'))
    with pytest.raises(ValueError, match='--path.*--shard|--shard.*--path'):
        dev.test(dev.declaration(), 'production-offline', ['tests/test_one.py'], [], shard=(1, 6))


def test_sharded_runner_keeps_offline_wrapper_marker_and_exit_code(monkeypatch):
    files = {f'tests/test_case_{i}.py' for i in range(12)}
    monkeypatch.setattr(dev, 'inventory', lambda *_: files)
    calls = []
    monkeypatch.setattr(dev, 'doctor', lambda *_: calls.append('doctor'))
    def execute(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=17)
    monkeypatch.setattr(dev.subprocess, 'run', execute)
    assert dev.test(dev.declaration(), 'production-offline', [], ['--collect-only'], shard=(2, 6)) == 17
    assert calls[0] == 'doctor'
    command = calls[1]
    assert command[1] == str(ROOT / '.github/scripts/offline-python.py')
    assert command[command.index('-m') + 1] == 'pytest'
    marker = command.index('not loopback')
    assert command[marker - 1] == '-m'
    assert command[marker + 1:-1] == dev.shard_files(files, ['tests'], (2, 6))
    assert command[-1] == '--collect-only'


def test_inventory_enrolls_both_pytest_filename_forms(monkeypatch):
    monkeypatch.setattr(dev, 'run', lambda *_a, **_k: SimpleNamespace(
        stdout='tests/test_first.py\0tests/second_test.py\0tests/conftest.py\0'))
    assert dev.inventory(dev.declaration()) == {'tests/test_first.py', 'tests/second_test.py'}


def workflow(name):
    return yaml.load((ROOT / '.github/workflows' / name).read_text(), Loader=yaml.BaseLoader)


def test_six_offline_jobs_keep_runtime_and_node_before_full_partition():
    value = workflow('validate-explorer.yml')
    offline = value['jobs']['offline']
    assert offline['strategy']['fail-fast'] == 'false'
    assert offline['strategy']['matrix']['shard'] == ['1', '2', '3', '4', '5', '6']
    assert offline['timeout-minutes'] == '45'  # headroom over the 27.4-minute slowest shard
    steps = offline['steps']
    runtime = next(i for i, s in enumerate(steps) if s.get('uses') == './.github/actions/setup-local-job-runtime')
    node = next(i for i, s in enumerate(steps) if s.get('uses') == './.github/actions/setup-node-project')
    consumer = next(i for i, s in enumerate(steps) if 'production-offline' in s.get('run', ''))
    assert runtime < consumer and node < consumer
    assert '--shard ${{ matrix.shard }}/6' in steps[consumer]['run']
    assert '--path' not in steps[consumer]['run'] and 'continue-on-error' not in offline
    assert 'continue-on-error' not in steps[consumer]
    setup = steps[runtime]
    assert setup['if'] == "github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository"
    assert setup['with']['artifact'] == '${{ vars.DOCSPEC_RUNTIME_ARTIFACT }}'


def test_offline_and_publish_jobs_alone_build_the_declared_tesseract():
    import tomllib
    from congress_api.lake.reading_versions import PDF_TESSERACT_SELECTIVE_RECOVERY_DECLARATION as declared
    pin = tomllib.loads((ROOT / 'test-suites.toml').read_text())['environment']['tesseract']
    assert f"libtesseract {pin['version']} " in declared and pin['eng_fast_sha256'] in declared
    assert pin['tests'] == [
        'packages/congress_api/tests/test_pdf_opt_in.py',
        'packages/viewer_publication/tests/test_body_text_publish.py',
    ]
    # Offline shards compute dynamically which shard(s) carry Tesseract tests (rest skip Tesseract).
    offline_steps = workflow('validate-explorer.yml')['jobs']['offline']['steps']
    probe = next(s for s in offline_steps if s.get('id') == 'shard-tools')
    assert 'shard-needs-tesseract --shard ${{ matrix.shard }}/6' in probe['run']
    offline_python = next(s for s in offline_steps if s.get('uses') == './.github/actions/setup-python-project')
    assert offline_steps.index(probe) < offline_steps.index(offline_python)
    assert offline_python['with']['tesseract'] == '${{ steps.shard-tools.outputs.tesseract }}'
    config = dev.declaration()
    shard_flags = [dev.shard_needs_tesseract(config, (i, 6)) for i in range(1, 7)]
    assert 1 <= shard_flags.count(True) <= len(pin['tests'])
    assert shard_flags.count(False) >= 6 - len(pin['tests'])
    # Fail closed if a declared Tesseract test path is renamed or misspelled.
    bad_config = {
        **config,
        'environment': {
            **config['environment'],
            'tesseract': {**config['environment']['tesseract'], 'tests': ['packages/missing/test_nonexistent.py']},
        },
    }
    with pytest.raises(ValueError, match='outside production-offline'):
        dev.shard_needs_tesseract(bad_config, (1, 6))
    # Publish unconditionally enables Tesseract.
    publish_steps = workflow('archive-jobs.yml')['jobs']['publish']['steps']
    publish_python = next(s for s in publish_steps if s.get('uses') == './.github/actions/setup-python-project')
    assert publish_python['with']['tesseract'] == 'true'
    for wf_name, job_name in (
        ('archive-jobs.yml', 'backfill'),
        ('archive-jobs.yml', 'maintenance'),
        ('capture-archive.yml', 'capture'),
    ):
        steps = workflow(wf_name)['jobs'][job_name]['steps']
        python = next(s for s in steps if s.get('uses') == './.github/actions/setup-python-project')
        assert python.get('with', {}).get('tesseract', 'false') == 'false'
    action = yaml.load((ROOT / '.github/actions/setup-python-project/action.yml').read_text(), Loader=yaml.BaseLoader)
    assert action['inputs']['tesseract']['default'] == 'false'
    assert action['inputs']['poppler']['default'] == 'true'
    built = [s for s in action['runs']['steps'] if 'tesseract' in s.get('name', '').lower()]
    assert len(built) == 4 and all(s['if'].startswith("inputs.tesseract == 'true'") for s in built)


def test_validate_caches_cargo_for_source_fetch():
    steps = workflow('validate-explorer.yml')['jobs']['validate']['steps']
    restore = next(i for i, s in enumerate(steps) if s.get('id') == 'cargo-cache')
    build = next(i for i, s in enumerate(steps) if 'packages/source-fetch/Cargo.toml' in s.get('run', ''))
    save = next(i for i, s in enumerate(steps) if s.get('uses') == 'actions/cache/save@v6'
                and 'packages/source-fetch/target' in s.get('with', {}).get('path', ''))
    assert restore < build < save
    assert steps[restore]['uses'] == 'actions/cache/restore@v6'
    assert steps[restore]['with']['path'] == steps[save]['with']['path']
    key = steps[restore]['with']['key']
    assert key == steps[save]['with']['key']
    assert 'packages/source-fetch/**/*.rs' in key and 'packages/source-fetch/src/**' not in key
    restore_keys = [line.strip() for line in steps[restore]['with']['restore-keys'].splitlines() if line.strip()]
    assert len(restore_keys) >= 2
    assert all(key.startswith(prefix) for prefix in restore_keys)


def test_required_validate_fails_if_any_offline_job_failed_or_was_cancelled():
    validate = workflow('validate-explorer.yml')['jobs']['validate']
    assert validate['needs'] == ['changes', 'offline']
    assert validate['if'] == "always() && needs.changes.outputs.cause_record_only != 'true'"
    # The verdict comes last and always runs, so this job's own lanes report even when a shard is red.
    gate = validate['steps'][-1]
    assert gate['if'] == 'always()' and gate['env']['OFFLINE_RESULT'] == '${{ needs.offline.result }}'
    assert gate['run'] == 'test "$OFFLINE_RESULT" = success'
    assert not any('if' in step and 'OFFLINE_RESULT' in str(step['if']) for step in validate['steps'][:-1])
    assert not any('production-offline' in step.get('run', '') for step in validate['steps'])
    # Other lanes still receive the same native runtime; their skips cannot grow.
    assert any(s.get('uses') == './.github/actions/setup-local-job-runtime' for s in validate['steps'])
    assert any('native-loopback' in s.get('run', '') for s in validate['steps'])


def lanes_workflows_run_whole():
    """Lanes some workflow step runs with `scripts/dev.py test <lane>`, not narrowed by --path."""
    runs = [step.get('run', '') for path in (ROOT / '.github/workflows').glob('*.yml')
            for job in workflow(path.name)['jobs'].values() for step in job.get('steps', [])]
    return {lane for run in runs if '--path' not in run for lane in re.findall(r'scripts/dev\.py test ([\w-]+)', run)}


def under(path, roots):
    return any(path == root or path.startswith(root.rstrip('/') + '/') for root in roots)


def test_a_lane_no_workflow_runs_holds_only_files_a_run_lane_selects():
    lanes, run = dev.declaration()['lanes'], lanes_workflows_run_whole()
    assert run <= lanes.keys()
    for name in lanes.keys() - run:
        covering = [root for other in run if lanes[other].get('marker') == lanes[name].get('marker')
                    for root in lanes[other]['roots']]
        assert not [root for root in lanes[name]['roots'] if not under(root, covering)], name


def test_every_loopback_test_file_is_in_a_loopback_lane_a_workflow_runs():
    """production-offline deselects `loopback` tests, so a file outside these roots never runs in CI (ct-na9t).

    The scan reads markers written in the test file; one a conftest adds would not be seen."""
    config, run = dev.declaration(), lanes_workflows_run_whole()
    roots = [root for name in run if config['lanes'][name].get('marker') == 'loopback'
             for root in config['lanes'][name]['roots']]
    marked = {path for path in dev.inventory(config) if re.search(r'\bmark\.loopback\b', (ROOT / path).read_text())}
    # Both forms: a decorated function and a module-level pytestmark.
    assert {'packages/viewer_publication/tests/test_upload_byte_identity.py',
            'packages/viewer_publication/tests/test_archive_multipart.py'} <= marked
    assert sorted(path for path in marked if not under(path, roots)) == []


@pytest.mark.parametrize('status,expected', [('success', 0), ('failure', 1), ('cancelled', 1), ('skipped', 1)])
def test_actual_required_gate_propagates_every_matrix_result(status, expected):
    gate = workflow('validate-explorer.yml')['jobs']['validate']['steps'][-1]
    assert 'OFFLINE_RESULT' in gate['env']
    result = subprocess.run(['/bin/bash', '-c', gate['run']],
                            env={**os.environ, 'OFFLINE_RESULT': status})
    assert result.returncode == expected


def test_update_data_installs_node_before_python_reader_regressions():
    assert 'meetings' not in workflow('update-data.yml')['jobs']
    steps = workflow('validate-explorer.yml')['jobs']['offline']['steps']
    node = next(i for i, s in enumerate(steps) if s.get('uses') == './.github/actions/setup-node-project')
    consumer = next(i for i, s in enumerate(steps) if 'production-offline' in s.get('run', ''))
    assert node < consumer


@pytest.mark.parametrize('status', range(6))
def test_actual_shard_shell_records_and_preserves_the_runner_exit(tmp_path, status):
    steps = workflow('validate-explorer.yml')['jobs']['offline']['steps']
    shell = next(step['run'] for step in steps if step.get('name') == 'Test the complete offline partition')
    shell = shell.replace('${{ matrix.shard }}', '1').replace('${{ runner.temp }}', str(tmp_path))
    binary = tmp_path / '.venv/bin/python'; binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$CALLS"\nexit "$RUNNER_EXIT"\n')
    binary.chmod(0o755)
    calls = tmp_path / 'calls.txt'
    result = subprocess.run(['/bin/bash', '-e', '-o', 'pipefail', '-c', shell], cwd=tmp_path,
        env={**os.environ, 'RUNNER_EXIT': str(status), 'CALLS': str(calls)}, capture_output=True, text=True)
    assert result.returncode == status
    assert result.stdout.splitlines() == [f'CT_OFFLINE_EXIT_STATUS={status}']
    assert calls.read_text().splitlines()[:6] == ['scripts/dev.py', 'test', 'production-offline', '--shard', '1/6', '--']
    assert '-v' in calls.read_text().splitlines()


def test_duration_weighted_shards_balance_heavy_files_across_partitions():
    files = {f'tests/test_case_{i:02}.py' for i in range(36)}
    heavy = {f'tests/test_case_{i:02}.py' for i in (5, 11, 17, 23, 29, 35)}
    durations = {name: (300_000 if name in heavy else 1_000) for name in files}
    parts = [dev.shard_files(files, ['tests'], (i, 6), durations=durations) for i in range(1, 7)]
    assert set().union(*map(set, parts)) == files
    assert sum(map(len, parts)) == len(files)
    for part in parts:
        assert part == sorted(part)
        assert sum(durations[name] for name in part) == 305_000
    assert parts == [dev.shard_files(reversed(sorted(files)), ['tests'], (i, 6), durations=durations)
                     for i in range(1, 7)]


def test_nonempty_partition_guarantees_every_shard_receives_work_despite_skew():
    files = {f'tests/test_case_{i}.py' for i in range(6)}
    durations = {name: (900_000 if name == 'tests/test_case_0.py' else 100) for name in files}
    parts = [dev.shard_files(files, ['tests'], (i, 6), durations=durations) for i in range(1, 7)]
    assert [len(part) for part in parts] == [1, 1, 1, 1, 1, 1]


@pytest.mark.parametrize('bad', [
    ['tests/test_a.py'],
    {'tests/test_a.py': 1.5},
    {'tests/test_a.py': True},
    {'tests/test_a.py': 0},
    {'tests/test_a.py': -10},
])
def test_invalid_shard_durations_refuse_corrupt_entries(bad):
    with pytest.raises(ValueError, match='duration'):
        dev.shard_files({'tests/test_a.py'}, ['tests'], (1, 1), durations=bad)


def test_junit_shard_durations_maps_testcases_to_enrolled_files_and_overlays_runs(tmp_path):
    enrolled = {
        'packages/example/tests/test_alpha.py',
        'packages/example/tests/test_skipped_mod.py',
        'tests/test_beta.py',
        'tests/test_fast.py',
    }
    xml1 = tmp_path / 'run1.xml'
    xml1.write_text(
        '<testsuite>'
        '<testcase classname="packages.example.tests.test_alpha.TestSuite" name="test_1" time="1.250"/>'
        '<testcase classname="packages.example.tests.test_alpha" name="test_2" time="0.750"/>'
        '<testcase classname="" name="packages.example.tests.test_skipped_mod" time="0.000">'
        '<skipped message="platform skip"/>'
        '</testcase>'
        '<testcase classname="tests.test_beta" name="test_b" time="10.000"/>'
        '<testcase classname="tests.test_fast" name="test_f" time="0.002"/>'
        '</testsuite>'
    )
    xml2 = tmp_path / 'run2.xml'
    xml2.write_text(
        '<testsuite>'
        '<testcase classname="tests.test_beta" name="test_b" time="4.400"/>'
        '</testsuite>'
    )
    measured = dev.junit_shard_durations([xml1, xml2], enrolled)
    assert measured == {
        'packages/example/tests/test_alpha.py': 2_000,
        'packages/example/tests/test_skipped_mod.py': dev.MIN_SHARD_DURATION_MS,
        'tests/test_beta.py': 4_400,
        'tests/test_fast.py': dev.MIN_SHARD_DURATION_MS,
    }
    for name, body, pattern in [
        ('unmapped.xml', '<testsuite><testcase classname="unknown.module" name="test_x" time="1.0"/></testsuite>',
         'unknown.module'),
        ('failed.xml', '<testsuite><testcase classname="tests.test_beta" name="test_b" time="0.01">'
                       '<failure message="boom"/></testcase></testsuite>', 'failed or errored'),
        ('errored.xml', '<testsuite><testcase classname="tests.test_beta" name="test_b" time="0.01">'
                        '<error message="setup"/></testcase></testsuite>', 'failed or errored'),
        ('empty.xml', '<testsuite tests="0"/>', 'no testcase'),
        ('wrong_root.xml', '<other><testcase classname="tests.test_beta" name="t" time="1.0"/></other>', 'JUnit'),
        ('truncated.xml', '<testsuite><testcase classname="tests.test_beta"', 'malformed JUnit XML'),
    ]:
        bad_xml = tmp_path / name
        bad_xml.write_text(body)
        with pytest.raises(ValueError, match=pattern):
            dev.junit_shard_durations([bad_xml], enrolled)


def test_committed_shard_durations_keep_every_production_offline_shard_within_budget():
    config = dev.declaration()
    files = dev.inventory(config)
    roots = config['lanes']['production-offline']['roots']
    enrolled = {item for item in files if any(
        item == root or item.startswith(root.rstrip('/') + '/') for root in roots)}
    durations = dev.load_shard_durations()
    unmeasured = sorted(enrolled - durations.keys())
    assert len(unmeasured) <= 25, (
        f'{len(unmeasured)} production-offline files lack recorded durations; '
        'refresh with: .venv/bin/python scripts/dev.py refresh-shard-durations <offline-*.xml> --merge'
    )
    parts = [dev.shard_files(files, roots, (i, 6), durations=durations) for i in range(1, 7)]
    loads = [sum(durations.get(name, dev.DEFAULT_SHARD_DURATION_MS) for name in part) for part in parts]
    max_file = max(durations.get(name, dev.DEFAULT_SHARD_DURATION_MS) for name in enrolled)
    assert max(loads) < 1_350_000  # 611 offline files across 6 shards (45m job timeout)
    assert max(loads) <= max(max_file, min(loads) + 30_000)


def test_refresh_shard_durations_cli_merges_active_files_and_drops_retired_paths(tmp_path, monkeypatch):
    enrolled = {'tests/test_kept.py', 'tests/test_updated.py'}
    monkeypatch.setattr(dev, 'inventory', lambda *_: enrolled)
    out = tmp_path / 'durations.json'
    out.write_text('{"tests/test_kept.py": 3200, "tests/test_retired.py": 9000}\n')
    xml = tmp_path / 'shard.xml'
    xml.write_text('<testsuite><testcase classname="tests.test_updated" name="t" time="7.5"/></testsuite>')
    assert dev.main(['refresh-shard-durations', str(xml), '--merge', '--out', str(out)]) == 0
    assert dev.load_shard_durations(out) == {'tests/test_kept.py': 3_200, 'tests/test_updated.py': 7_500}
    with pytest.raises(SystemExit) as rejected:
        dev.main(['refresh-shard-durations', str(xml), '--lane', 'storage-loopback', '--out', str(out)])
    assert rejected.value.code == 2


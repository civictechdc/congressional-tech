"""Every pytest session in this checkout tests this checkout's code on the engine it pins.

scripts/dev.py doctor checks the same before a lane, but a direct pytest run skips
doctor: on 2026-11-02 a re-check ran another checkout's .venv/bin/pytest here and
imported that checkout's packages without a word. Lanes with their own config file
(explorer-mcp) have their own rootdir and never load this file.
"""
import importlib.util
import os
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location('_checkout_preflight', Path(__file__).parent / 'scripts/dev.py')
dev = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dev)

_LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')
_PROXY_ENV_VARS = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')


def _exempt_loopback_from_proxy():
    """Keep loopback test servers reachable when the shell configures a proxy.

    Tests start local servers on 127.0.0.1 and read them back with urllib (or
    spawn helpers that do). Both honor HTTP(S)_PROXY, so a shell with a proxy
    configured sends loopback requests to the proxy, which answers HTTP 400.
    Leave NO_PROXY/no_proxy untouched when no proxy env var is configured
    (avoiding suppressing macOS SystemConfiguration proxies), preserve '*' as
    an exact wildcard, and otherwise exempt only loopback hosts while keeping
    caller exemptions and external proxies active; subprocesses inherit this.
    """
    if not any(os.environ.get(name, '').strip() for name in _PROXY_ENV_VARS):
        return
    hosts = []
    for name in ('NO_PROXY', 'no_proxy'):
        for host in os.environ.get(name, '').split(','):
            cleaned = host.strip()
            if cleaned and cleaned not in hosts:
                hosts.append(cleaned)
    if '*' in hosts:
        os.environ['NO_PROXY'] = '*'
        os.environ['no_proxy'] = '*'
        return
    for host in _LOOPBACK_HOSTS:
        if host not in hosts:
            hosts.append(host)
    merged = ','.join(hosts)
    os.environ['NO_PROXY'] = merged
    os.environ['no_proxy'] = merged


def pytest_configure(config):
    # A test of the nightly's failure path must not alert the person at this Mac: notify_failure
    # posts a real "Archive nightly publish" notification unless this is set (2026-11-17: each
    # local run of test_archive_publish_job.py popped one, and read as a nightly failing here).
    os.environ['ARCHIVE_NIGHTLY_NO_MACOS_NOTIFY'] = '1'
    # Never append synthetic test warnings into a real GitHub Actions job summary.
    os.environ.pop('GITHUB_STEP_SUMMARY', None)
    _exempt_loopback_from_proxy()
    declaration = dev.declaration()
    errors = dev.checkout_errors(declaration)
    for lane, spec in declaration['lanes'].items():
        if os.environ.get(spec.get('required_job_config_env', '')):
            try:
                dev.job_runtime(declaration, lane)
            except ValueError as error:
                errors.append(str(error))
            break
    if errors:
        raise pytest.UsageError('This session would not test this checkout:\n' + '\n'.join(errors))

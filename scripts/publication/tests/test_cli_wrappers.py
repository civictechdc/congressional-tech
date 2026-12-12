"""Verify CLI wrapper help behavior, argument parsing, and retirement contracts."""
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / 'scripts' / 'publication'

PUBLICATION_WRAPPERS = [
    'backfill-uncompressed-pdfs.py',
    'export-odcs-contracts.py',
    'publish-ddk-sidecar.py',
    'publish-docspec-runtime.py',
]


@pytest.mark.parametrize('script_name', PUBLICATION_WRAPPERS)
def test_all_publication_wrappers_help_exits_zero(script_name):
    script_path = SCRIPTS_DIR / script_name
    result = subprocess.run(
        [sys.executable, str(script_path), '--help'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f'{script_name} --help failed with code {result.returncode}:\n{result.stderr}'
    assert 'usage:' in result.stdout.lower()


def test_staged_catalog_requires_both_exact_release_ids():
    import runpy
    check = runpy.run_path(str(SCRIPTS_DIR / 'publish-explorer-enrichments.py'))['check_archive']
    old, new, other = 'a' * 64, 'b' * 64, 'c' * 64
    live = dict(release_id=old)
    staged = dict(release_id=new, previous_release_id=old)
    check(old, live)
    check(new, live, staged_after=old, staged=staged)
    with pytest.raises(ValueError):
        check(new, live)
    for predecessor, successor in [
        (old, None), (other, staged), (old, dict(staged, previous_release_id=other)),
        (old, dict(staged, release_id=other)), (old, dict(release_id=new))
    ]:
        with pytest.raises(ValueError):
            check(new, live, staged_after=predecessor, staged=successor)

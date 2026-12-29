"""The installed archive readers must match the locked wheels and their build receipts."""
from base64 import urlsafe_b64encode
import csv
from hashlib import sha256
from importlib.metadata import distribution
from io import TextIOWrapper
import json
from pathlib import Path
import tomllib
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('name', ['spicy-docs', 'spicy-docs-citations', 'spicy-docs-persons'])
def test_vendored_reader_record_and_installed_sources_match_receipt(name):
    lock = tomllib.loads((ROOT / 'uv.lock').read_text())
    package, = (p for p in lock['package'] if p['name'] == name)
    wheel = ROOT / package['source']['path']
    assert wheel.parent == ROOT / 'vendor'
    receipt = json.loads(wheel.with_name(wheel.name.removesuffix('-py3-none-any.whl') + '.json').read_text())
    installed = distribution(name)
    assert receipt['package'] == name
    assert receipt['version'] == installed.version == package['version']
    assert receipt['filename'] == wheel.name
    assert receipt['byte_size'] == wheel.stat().st_size
    assert receipt['sha256'] == sha256(wheel.read_bytes()).hexdigest()
    assert package['wheels'] == [dict(filename=wheel.name, hash='sha256:' + receipt['sha256'])]
    assert receipt['wheel_record_hashes_verified'] is True

    with ZipFile(wheel) as archive:
        files = [info.filename for info in archive.infolist() if not info.is_dir()]
        assert len(files) == len(set(files))
        record, = (path for path in files if path.endswith('.dist-info/RECORD'))
        with TextIOWrapper(archive.open(record), encoding='utf-8', newline='') as stream:
            rows = list(csv.reader(stream))
        assert sorted(path for path, _, _ in rows) == sorted(files)
        sources = {}
        for path, digest, size in rows:
            if path == record:
                assert digest == size == ''
                continue
            data = archive.read(path)
            assert len(data) == int(size), path
            checksum = sha256(data)
            assert digest == 'sha256=' + urlsafe_b64encode(checksum.digest()).decode().rstrip('='), path
            if path.startswith(name.replace('-', '_') + '/'):
                sources[path] = checksum.hexdigest()
                assert installed.locate_file(path).read_bytes() == data, path
        assert sources == receipt['source_package_files']

"""Package an archive search index for lossless Zstandard transport."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import tarfile

import zstandard as zstd


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def package(root, destination):
    manifest = json.loads((root / 'manifest.json').read_bytes())
    packs = manifest['packs']
    pack_names = [pack['file'] for pack in packs.values()]
    rerank_names = [pack['rerank'] for pack in packs.values() if pack['rerank']]
    names = ['manifest.json', 'catalog-labels.json', 'search.sqlite', *pack_names, *rerank_names]
    if len(set(names)) != len(names) or any(Path(name).name != name for name in names):
        raise ValueError('Unexpected filename in the VPack manifest')
    sources = {name: root / name for name in names}
    raw_bytes = {name: path.stat().st_size for name, path in sources.items()}
    pack_hashes = {pack['file']: pack['sha256'].removeprefix('sha256:') for pack in packs.values()}
    native_hashes = {name: checksum(path) for name, path in sources.items()}
    if any(native_hashes[name] != pack_hashes[name] for name in pack_names):
        raise ValueError('A VPack differs from the released search manifest')
    compressor = zstd.ZstdCompressor(level=3, write_checksum=True)
    pack_transport_bytes = sum(len(compressor.compress(sources[name].read_bytes())) for name in pack_names)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, prefix='.transfer-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with compressor.stream_writer(stream, closefd=False) as encoded:
                with tarfile.open(fileobj=encoded, mode='w|') as archive:
                    for name in names:
                        archive.add(sources[name], arcname=name, recursive=False)
            stream.flush()
            with temporary.open('rb') as data:
                with zstd.ZstdDecompressor().stream_reader(data) as decoded:
                    with tarfile.open(fileobj=decoded, mode='r|') as archive:
                        verified = set()
                        for member in archive:
                            if not member.isfile() or member.name not in native_hashes or member.name in verified:
                                raise ValueError(f'Unexpected archive member {member.name}')
                            with archive.extractfile(member) as entry:
                                expected = native_hashes[member.name]
                                if hashlib.file_digest(entry, 'sha256').hexdigest() != expected:
                                    raise ValueError(f'Transport changed {member.name}')
                            verified.add(member.name)
                    # Consume the end of the frame so the transport checksum is checked.
                    while decoded.read(1 << 20):
                        pass
            if verified != set(names):
                raise ValueError('Transport archive is missing index files')
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return dict(release_id=manifest['release_id'], compression='zstd-3',
                native_pack_bytes=sum(raw_bytes[name] for name in pack_names),
                individual_compressed_pack_bytes=pack_transport_bytes,
                native_rerank_bytes=sum(raw_bytes[name] for name in rerank_names),
                sqlite_bytes=raw_bytes['search.sqlite'], native_bundle_bytes=sum(raw_bytes.values()),
                compressed_bundle_bytes=destination.stat().st_size, verified_members=len(verified),
                bundle_sha256=checksum(destination))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(package(args.index, args.output), indent=2))

"""Read bounded ZIP member bytes and provenance without filesystem extraction.

Consume the iterator sequentially to retain at most one expanded member at a
time. Member names are source text, never destination paths. Nested ZIPs are
ordinary member bytes; a second extraction depth is refused by default.
"""

from dataclasses import dataclass
from pathlib import PureWindowsPath
import zlib
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from congress_api.parsers.file_wrapper import regular_file
from congress_shared.zip_archive import (
    ArchiveReadError as ArchiveReadError,
    ZipLimits as ZipLimits,
    _ArchiveView as _ArchiveView,
    _directory_preflight as _directory_preflight,
    open_zip_archive as open_zip_archive,
    read_zip_member_prefix,
    validate_zip_directory as validate_zip_directory,
)


@dataclass(frozen=True)
class ArchiveMember:
    archive_path: str
    entry_index: int
    original_name: str
    declared_bytes: int
    compressed_bytes: int
    status: str
    data: bytes | None = None
    error_type: str | None = None
    unsafe_name: bool = False
    nested_archive: bool = False
    source_offset: int | None = None


def iter_archive_members(body, *, archive_path, limits):
    """Share retention limits for ZIP entries and supported regular-file wrappers."""
    if not body.startswith(b'rtfd'):
        yield from iter_zip_members(body, archive_path=archive_path, limits=limits)
        return
    if len(body) > limits.max_archive_bytes:
        raise ArchiveReadError('archive_size_limit', 'File wrapper exceeds its limit')
    try:
        file = regular_file(body)
    except ValueError as exc:
        raise ArchiveReadError('unsupported_format', 'Unsupported file wrapper') from exc
    size = len(file.data)
    status = ('member_size_limit' if size > limits.max_member_bytes else
              'aggregate_size_limit' if size > limits.max_total_bytes else 'completed')
    yield ArchiveMember(archive_path, 0, file.name, size, size, status,
        data=file.data.tobytes() if status == 'completed' else None,
        unsafe_name=_unsafe_name(file.name), source_offset=file.offset,
        nested_archive=file.data[:4] in (b'rtfd', b'PK\x03\x04', b'PK\x05\x06'))


def _unsafe_name(name):
    parts = name.replace('\\', '/').split('/')
    return (not name or '\x00' in name or name.startswith(('/', '\\'))
            or bool(PureWindowsPath(name).drive) or '..' in parts)


def is_office_zip(body: bytes, *, limits: ZipLimits = ZipLimits()):
    """Identify Open XML or OpenDocument using the shared bounded inspector.

    Open XML reads directory names; OpenDocument reads only its small mimetype.
    A generic archive containing a stored Office document remains generic.
    Malformed or refused archives return False for the normal reader to report.
    """
    try:
        return inspect_office_zip(body, limits=limits)
    except (ArchiveReadError, BadZipFile, UnicodeError, ValueError, NotImplementedError):
        return False


def inspect_office_zip(body: bytes, *, limits: ZipLimits = ZipLimits()):
    """Identify Open XML or OpenDocument bytes, reporting refused ZIP reads.

    Only a bounded root mimetype member is decompressed for OpenDocument. A
    malformed or refused archive cannot be mistaken for a generic archive.
    """
    if len(body) > limits.max_archive_bytes:
        raise ArchiveReadError('archive_size_limit', 'ZIP archive bytes exceed their limit')
    end = _directory_preflight(body, limits)
    with _ArchiveView(body, end) as view, ZipFile(view) as archive:
        entries = archive.infolist()
        if any(info.orig_filename == '[Content_Types].xml' for info in entries):
            return True
        for info in entries:
            if info.orig_filename != 'mimetype':
                continue
            if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                raise ArchiveReadError('unsupported_mimetype', 'Office mimetype is unreadable')
            if info.file_size > 256 or info.compress_size > 512:
                raise ArchiveReadError('mimetype_size_limit', 'Office mimetype exceeds its bound')
            data = read_zip_member_prefix(archive, info, byte_limit=257)
            if len(data) != info.file_size:
                raise ArchiveReadError('corrupt_archive', 'Office mimetype size disagrees')
            if data.strip().startswith(b'application/vnd.oasis.opendocument.'):
                return True
    return False


def iter_zip_members(body: bytes, *, archive_path: str,
                     limits: ZipLimits = ZipLimits(), depth: int = 0, wanted_names=None):
    """Yield complete bytes or an explicit failure for each non-directory entry.

    Positions include directory entries, so duplicate source names stay distinct.
    Only stored and DEFLATE compression are admitted: their readers bound output
    during decompression. ZIP64 and split archives are explicitly unsupported.
    Archive-level errors raise ArchiveReadError; corrupt members yield failures
    and allow subsequent independent members to be inspected. Once the aggregate
    limit is reached, remaining entries yield refusals without decompression.
    """
    if depth < 0:
        raise ValueError('ZIP depth must be nonnegative')
    if depth >= limits.max_depth:
        raise ArchiveReadError('nesting_limit', 'ZIP extraction depth exceeds its limit')
    total = 0
    exhausted = False
    with open_zip_archive(body, limits=limits) as archive:
        for position, info in enumerate(archive.infolist()):
            if info.is_dir() or (wanted_names is not None and info.orig_filename not in wanted_names):
                continue
            context = dict(archive_path=archive_path, entry_index=position,
                           original_name=info.orig_filename,
                           declared_bytes=info.file_size,
                           compressed_bytes=info.compress_size,
                           unsafe_name=_unsafe_name(info.orig_filename))
            if exhausted:
                yield ArchiveMember(**context, status='aggregate_size_limit')
                continue
            if info.flag_bits & 1:
                yield ArchiveMember(**context, status='encrypted_member')
                continue
            if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                yield ArchiveMember(**context, status='unsupported_compression')
                continue
            if info.file_size > limits.max_member_bytes:
                yield ArchiveMember(**context, status='member_size_limit')
                continue
            if info.file_size > limits.max_total_bytes - total:
                exhausted = True
                yield ArchiveMember(**context, status='aggregate_size_limit')
                continue
            data = bytearray()
            status, error_type = 'completed', None
            try:
                with archive.open(info) as source:
                    while True:
                        budget = min(limits.max_member_bytes - len(data),
                                     limits.max_total_bytes - total)
                        chunk = source.read(min(64 * 1024, budget + 1))
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limits.max_total_bytes:
                            status, exhausted = 'aggregate_size_limit', True
                            break
                        if len(data) + len(chunk) > limits.max_member_bytes:
                            status = 'member_size_limit'
                            break
                        data.extend(chunk)
            except (BadZipFile, EOFError, OSError, ValueError, RuntimeError,
                    NotImplementedError, zlib.error) as exc:
                status, error_type = 'corrupt_member', type(exc).__name__
            payload = bytes(data) if status == 'completed' else None
            del data
            yield ArchiveMember(**context, status=status, error_type=error_type,
                            data=payload, nested_archive=bool(payload and payload.startswith(
                                (b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08'))))
            # Do not retain the previous payload while buffering the next member.
            del payload

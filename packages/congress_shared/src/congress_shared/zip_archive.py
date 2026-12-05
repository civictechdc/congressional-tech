"""Read bounded ZIP data from bytes without writing extracted files."""

from contextlib import contextmanager
from dataclasses import dataclass
from io import RawIOBase
import struct
from zipfile import BadZipFile, ZipFile


@dataclass(frozen=True)
class ZipLimits:
    max_archive_bytes: int = 64 * 1024**2
    max_member_bytes: int = 64 * 1024**2
    max_total_bytes: int = 128 * 1024**2
    max_members: int = 1024
    max_directory_bytes: int = 1024**2
    max_depth: int = 1

    def __post_init__(self):
        if any(value <= 0 for value in vars(self).values()):
            raise ValueError('ZIP limits must be positive')


class ArchiveReadError(ValueError):
    """Archive-level refusal with a stable status for acquisition receipts."""

    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class _ArchiveView(RawIOBase):
    """Seekable read-only bytes view that avoids a second archive-sized buffer."""

    def __init__(self, body, end):
        self.body, self.end, self.position = memoryview(body), end, 0

    def close(self):
        if not self.closed:
            self.body.release()
        super().close()

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        position = offset + (0 if whence == 0 else self.position if whence == 1 else self.end)
        if whence not in (0, 1, 2) or (whence == 0 and position < 0):
            raise ValueError('Invalid archive seek')
        # Match BytesIO: relative backward seeks clamp to the start. ZipFile
        # probes before the start of small archives when looking for comments.
        self.position = max(0, position)
        return self.position

    def read(self, size=-1):
        end = self.end if size < 0 else min(self.end, self.position + size)
        value = self.body[self.position:end].tobytes()
        self.position = max(self.position, end)
        return value


def _directory_preflight(body, limits):
    """Bound the central directory before ZipFile allocates its entry objects."""
    start = max(0, len(body) - 22 - 65535)
    end = len(body)
    while True:
        offset = body.rfind(b'PK\x05\x06', start, end)
        if offset < 0:
            raise ArchiveReadError('corrupt_archive', 'ZIP end record is missing')
        if offset + 22 <= len(body):
            comment_size = struct.unpack_from('<H', body, offset + 20)[0]
            if offset + 22 + comment_size == len(body):
                break
        end = offset
    disk, directory_disk, disk_count, count, size, directory_offset = struct.unpack_from(
        '<4H2I', body, offset + 4)
    if count == 65535 or size == 0xffffffff or directory_offset == 0xffffffff:
        raise ArchiveReadError('unsupported_zip64', 'ZIP64 end records are unsupported')
    if disk or directory_disk or disk_count != count:
        raise ArchiveReadError('unsupported_multidisk', 'Split ZIP archives are unsupported')
    if count > limits.max_members:
        raise ArchiveReadError('member_count_limit', 'ZIP entry count exceeds its limit')
    if size > limits.max_directory_bytes:
        raise ArchiveReadError('directory_size_limit', 'ZIP central directory exceeds its limit')
    cursor = offset - size
    if cursor < 0:
        raise ArchiveReadError('corrupt_archive', 'ZIP central directory exceeds the archive')
    with memoryview(body) as source, source[cursor:offset] as directory:
        validate_zip_directory(directory, expected_count=count, limits=limits)
    return offset + 22


def validate_zip_directory(data, *, expected_count, limits):
    """Validate bounded directory bytes before allocating ZipFile entry objects."""
    if len(data) > limits.max_directory_bytes or expected_count > limits.max_members:
        raise ArchiveReadError('directory_size_limit', 'ZIP directory exceeds its limits')
    cursor, actual_count = 0, 0
    while cursor < len(data):
        if cursor + 46 > len(data) or data[cursor:cursor + 4] != b'PK\x01\x02':
            raise ArchiveReadError('corrupt_archive', 'Invalid ZIP central directory entry')
        name, extra, comment = struct.unpack_from('<3H', data, cursor + 28)
        cursor += 46 + name + extra + comment
        actual_count += 1
        if actual_count > limits.max_members:
            raise ArchiveReadError('member_count_limit', 'ZIP entry count exceeds its limit')
    if cursor != len(data) or actual_count != expected_count:
        raise ArchiveReadError('corrupt_archive', 'ZIP directory sizes or counts disagree')


@contextmanager
def open_zip_archive(body: bytes, *, limits: ZipLimits):
    """Open a ZIP whose stored size, central directory and entry count fit the shared limits."""
    if len(body) > limits.max_archive_bytes:
        raise ArchiveReadError('archive_size_limit', 'ZIP archive bytes exceed their limit')
    end = _directory_preflight(body, limits)
    with _ArchiveView(body, end) as view:
        # Comments do not describe members. Omit them from the view so ZIP end
        # signatures inside comments cannot confuse the stdlib end-record scan.
        try:
            archive = ZipFile(view)
        except (BadZipFile, UnicodeError, ValueError, NotImplementedError) as exc:
            raise ArchiveReadError('corrupt_archive', type(exc).__name__) from exc
        with archive:
            yield archive


def read_zip_member_prefix(archive, member, *, byte_limit):
    """Read up to a caller's byte limit from a member of an opened in-memory ZIP."""
    with archive.open(member) as source:
        return source.read(byte_limit)

"""Encode the native writer's ordered rows in the public, page-indexed layout."""
from hashlib import file_digest, md5, sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import pyarrow as pa
import pyarrow.parquet as pq


RELEASE_ROW_GROUP_ROWS = 16_384
# Wide nested tables need smaller groups. The narrow ballot table has over
# ten million rows and needs larger groups to fit the shared footer limit.
ROW_GROUP_OVERRIDES = {
    'bills': 4096, 'detail': 32_768, 'meetings': 2048, 'member_votes': 131_072, 'videos': 4096,
}
TARGET_GROUP_BYTES = 10 << 20
# Match committee_explorer.parquet: cap dictionary pages at 48 KiB so high-cardinality
# columns like witness_keys fall back to PLAIN instead of stalling HTTP range readers.
DICTIONARY_PAGE_SIZE_LIMIT = 48 * 1024


def parquet_metadata_sha256(path):
    """SHA-256 of the Parquet FileMetaData bytes only (excluding 4-byte length and PAR1 trailer).

    Matches DDK's canonical ``footerSha256`` (``ddk.catalog_query.compute_parquet_footer_sha256``
    and ``docspec-rs``). Distinct from ``body_text_export.footer_sha256``, which includes the
    8-byte length+magic trailer for ``derived/body_text/current.json``.
    """
    with Path(path).open('rb') as source:
        source.seek(0, 2)
        file_size = source.tell()
        if file_size < 12:
            raise ValueError('Export is not a Parquet file')
        source.seek(0)
        if source.read(4) != b'PAR1':
            raise ValueError('Export is not a Parquet file')
        source.seek(-8, 2)
        tail = source.read(8)
        if tail[4:] != b'PAR1':
            raise ValueError('Export is not a Parquet file')
        metadata_len = int.from_bytes(tail[:4], 'little')
        if metadata_len <= 0 or metadata_len > file_size - 12:
            raise ValueError('Export Parquet footer length is invalid')
        source.seek(file_size - 8 - metadata_len)
        metadata = source.read(metadata_len)
        if len(metadata) != metadata_len:
            raise ValueError('Export Parquet footer was truncated while hashing')
        return sha256(metadata).hexdigest()


def verify_release_export(item, outputs):
    """Match a manifest file to its native result and any recorded re-encoding."""
    name = item['name']
    matches = [output for output in outputs if output['name'] == name]
    if len(matches) != 1 or matches[0]['rows'] != item['rows']:
        raise ValueError(f'Release file differs from the native export result: {name}')
    native = matches[0]
    encoded = native.get('release_encoding', native)
    if 'release_encoding' in native:
        source = encoded.get('source_sha256') if isinstance(encoded, dict) else None
        if not isinstance(source, str) or not re.fullmatch('[0-9a-f]{64}', source) or source != native['sha256']:
            raise ValueError(f'Release encoding differs from its native input: {name}')
    if any(encoded.get(key) != item[key] for key in ('name', 'sha256', 'md5', 'size', 'rows')):
        raise ValueError(f'Release file differs from the recorded native export or release encoding: {name}')
    if 'footer_sha256' in item:
        footer = item['footer_sha256']
        if not isinstance(footer, str) or not re.fullmatch('[0-9a-f]{64}', footer):
            raise ValueError(f'Release file footer_sha256 must be 64-char lowercase hex: {name}')
        if ('footer_sha256' in encoded or 'release_encoding' in native) and encoded.get('footer_sha256') != footer:
            raise ValueError(f'Release file footer_sha256 differs from the recorded native export or release encoding: {name}')


def _row_groups(parquet, max_rows, *, compact_strings=False, batch_size=1024):
    pending = []
    rows = size = 0
    for batch in parquet.iter_batches(batch_size=batch_size, use_threads=False):
        if compact_strings:
            # Ballot rows repeat the same vote, member and provenance strings.
            # Buffer dictionary arrays so sizing counts the resident values.
            batch = pa.RecordBatch.from_arrays([
                column.dictionary_encode() if pa.types.is_string(column.type) else column
                for column in batch.columns
            ], names=batch.schema.names)
        start = 0
        while start < batch.num_rows:
            piece = batch.slice(start, max_rows - rows)
            if rows and size + piece.nbytes > TARGET_GROUP_BYTES:
                yield pa.Table.from_batches(pending)
                pending = []
                rows = size = 0
                continue
            # Bisect a wide batch. A single oversized row stays indivisible
            # and the publication gate checks its actual encoded size.
            while piece.num_rows > 1 and piece.nbytes > TARGET_GROUP_BYTES:
                piece = piece.slice(0, piece.num_rows // 2)
            pending.append(piece)
            rows += piece.num_rows
            size += piece.nbytes
            start += piece.num_rows
            if rows == max_rows or size >= TARGET_GROUP_BYTES:
                yield pa.Table.from_batches(pending)
                pending = []
                rows = size = 0
    if pending:
        yield pa.Table.from_batches(pending)


class _ReleaseSink:
    """Record the release identity during the writer's sequential output pass."""

    def __init__(self, stream):
        self.stream = stream
        self.sha256 = sha256()
        self.md5 = md5()

    def write(self, data):
        written = self.stream.write(data)
        self.sha256.update(data[:written])
        self.md5.update(data[:written])
        return written

    @property
    def closed(self):
        return self.stream.closed

    def tell(self):
        return self.stream.tell()

    def flush(self):
        self.stream.flush()


def write_release_parquet(source, target, settings, native):
    """Preserve schema and physical row order, including empty tables."""
    stream = NamedTemporaryFile(dir=target.parent, prefix=target.name + '.', suffix='.partial', delete=False)
    temporary = Path(stream.name)
    try:
        with stream, source.open('rb') as raw:
            if file_digest(raw, 'sha256').hexdigest() != native['sha256']:
                raise ValueError(f'Native export digest differs for {source.name}')
            raw.seek(0)
            parquet = pq.ParquetFile(raw)
            rows = parquet.metadata.num_rows
            if rows != native['rows']:
                raise ValueError(f'Native export row count differs for {source.name}')
            sink = _ReleaseSink(stream)
            ballots = target.stem == 'member_votes'
            with pq.ParquetWriter(
                sink, parquet.schema_arrow, compression='zstd', compression_level=3,
                # The site reader supports plain and dictionary encoding on v1 pages.
                data_page_version='1.0', data_page_size=256 * 1024, write_page_index=True, write_batch_size=128,
                max_rows_per_page=1024 if settings['profile'] == 'lookup' else None,
                use_compliant_nested_type=False,
                use_dictionary=True if ballots else settings['dictionary_columns'],
                dictionary_pagesize_limit=DICTIONARY_PAGE_SIZE_LIMIT,
            ) as writer:
                max_rows = ROW_GROUP_OVERRIDES.get(target.stem, RELEASE_ROW_GROUP_ROWS)
                for group in _row_groups(parquet, max_rows, compact_strings=ballots):
                    if ballots:
                        group = group.cast(parquet.schema_arrow)
                    writer.write_table(group, row_group_size=group.num_rows)
            size = stream.tell()
        footer_digest = parquet_metadata_sha256(temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return dict(
        name=target.name, rows=rows, size=size,
        sha256=sink.sha256.hexdigest(), md5=sink.md5.hexdigest(), footer_sha256=footer_digest,
    )

"""Pure-stdlib ``FSHI0001`` sparse hash-inline index writer matching ``fast-search``.

Produces byte-compatible ``sparse_hi.meta.bin``, ``sparse_hi.buckets.bin``, and
``sparse_hi.ext.bin`` files readable by ``apps/explorer_mcp/cloudflare/src/edge_fshi.ts``
and ``fast_search.sparse_hash_inline.FSHI1Index`` with zero dependency on
``fast_search`` or ``numpy``.
"""
from __future__ import annotations

from array import array
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import struct
import tempfile
from typing import Any

from .archive_edge_fsek2 import (
    _serialize_sectioned,
    derive_hash_keys,
    siphash24_64,
    splitmix64,
    splitmix64_finalize,
)
from .archive_edge_graph import crc32c

FSHI_V1_MAGIC: bytes = b'FSHI0001'
FSHI_V1_SCHEMA_VERSION: str = '1'
C2HB_BUCKET_MAGIC: bytes = b'C2HB'
C2HB_HEADER_SIZE: int = 16
C2HB_SLOT_SIZE: int = 14
C2HB_EXT_PTR_FLAG: int = 0x8000
C2HB_OFFSET_MASK: int = 0x7FFF

DEFAULT_HOT_HEAD_SIZE: int = 65_536
DEFAULT_BUCKET_BYTES: int = 4_096
DEFAULT_INLINE_CAP_BYTES: int = 128
DEFAULT_ALPHA_TARGET: float = 0.65
MAX_ALPHA_TARGET: float = 0.70
PLACEMENT_POLICY: str = 'bfd_h1_pref_2choice'
DEFAULT_HASH_SEED: int = 0x517C_C1B7_2722_0A95
DEFAULT_BLOCK_SIZE: int = 128

_MASK64: int = 0xFFFF_FFFF_FFFF_FFFF
_H1_KEY_MIX: int = 0x9E37_79B9_7F4A_7C15
_H2_KEY_MIX: int = 0xBF58_476D_1CE4_E5B9
_MAX_U32: int = 0xFFFF_FFFF
_TOKEN_RE = re.compile(r'[^\W_]+', re.UNICODE)
_SUPPORTED_CODECS: frozenset[str] = frozenset({'impact_global_u8', 'impact_perterm_u4'})
_U32_PACK = struct.Struct('<I').pack
_U32_U16_PACK = struct.Struct('<IH').pack
_EXT_PTR_U8_PACK = struct.Struct('<QII').pack
_EXT_PTR_U4_PACK = struct.Struct('<QIIH').pack
_F32_STRUCT = struct.Struct('<f')
_F16_STRUCT = struct.Struct('<e')
_U16_STRUCT = struct.Struct('<H')


@dataclass(frozen=True)
class HashInlineBuildStats:
    """Build diagnostics for a ``FSHI0001`` split sparse directory."""

    num_docs: int
    vocab_size: int
    nnz: int
    hot_head_size: int
    tail_terms: int
    inline_terms: int
    ext_ptr_terms: int
    num_buckets: int
    bucket_bytes: int
    inline_cap_bytes: int
    alpha_target: float
    realized_alpha: float
    h1_placed: int
    h2_placed: int
    overflow_placed: int
    max_overflow_hint: int
    seq_q_tail_rate: float
    meta_bytes: int
    buckets_bytes: int
    ext_postings_bytes: int
    hash_seed: int
    val_codec: str


@dataclass(frozen=True)
class BinaryFuse8:
    """Clean-room 8-bit Binary Fuse filter matching ``fast_search._sparse_primitives.BinaryFuse8``."""

    seed: int
    segment_length: int
    segment_count: int
    array_length: int
    fingerprints: bytes


def _require_strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{name} must be an int, got {type(value).__name__}')
    return value


def _validate_filename(name: str, field: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or '/' in name
        or '\\' in name
        or '\x00' in name
        or name in ('.', '..')
        or Path(name).name != name
    ):
        raise ValueError(f'Unsafe FSHI0001 {field} filename: {name!r}')
    return name


def _validate_config(
    *,
    bucket_bytes: int,
    inline_cap_bytes: int,
    alpha_target: float,
    val_codec: str,
    block_size: int,
    hot_head_size: int,
    tokenizer: str,
) -> tuple[int, int, float, int, int]:
    bb = _require_strict_int(bucket_bytes, 'bucket_bytes')
    cap = _require_strict_int(inline_cap_bytes, 'inline_cap_bytes')
    bs = _require_strict_int(block_size, 'block_size')
    hot = _require_strict_int(hot_head_size, 'hot_head_size')
    if tokenizer != 'plain':
        raise ValueError(f"Unsupported FSHI0001 tokenizer={tokenizer!r} (only 'plain' is supported)")
    if bb not in (4096, 8192):
        raise ValueError(f'FSHI0001 bucketBytes must be 4096 or 8192, got {bb}')
    max_cap = 512 if bb == 4096 else 2048
    if cap < 0 or cap > max_cap:
        raise ValueError(f'FSHI0001 inlineCapBytes={cap} violates bound 0..={max_cap} for bucketBytes={bb}')
    if isinstance(alpha_target, bool) or not isinstance(alpha_target, (int, float)):
        raise ValueError(f'FSHI0001 alphaTarget must be a finite float, got {alpha_target!r}')
    alpha = float(alpha_target)
    if not math.isfinite(alpha) or alpha <= 0.0 or alpha > MAX_ALPHA_TARGET:
        raise ValueError(f'FSHI0001 alphaTarget={alpha!r} violates bound (0, {MAX_ALPHA_TARGET}]')
    if val_codec not in _SUPPORTED_CODECS:
        raise ValueError(f'Unsupported FSHI0001 valCodec={val_codec!r}')
    if bs < 16 or bs > 128 or (bs & 1) != 0:
        raise ValueError(f'FSHI0001 blockSize must be even in 16..=128, got {bs}')
    if hot < 0:
        raise ValueError(f'FSHI0001 hotHeadSize must be >= 0, got {hot}')
    return bb, cap, alpha, bs, hot


def _f32(x: float) -> float:
    return _F32_STRUCT.unpack(_F32_STRUCT.pack(x))[0]


def _f16_bits(x: float) -> int:
    return _U16_STRUCT.unpack(_F16_STRUCT.pack(x))[0]


def _f32_from_f16_bits(bits: int) -> float:
    return _f32(_F16_STRUCT.unpack(_U16_STRUCT.pack(bits & 0xFFFF))[0])


def _format_u64_hex(val: int) -> str:
    return f'0x{int(val) & _MASK64:016x}'


def _tokenize_plain(text: str, *, lowercase: bool, min_token_len: int) -> list[str]:
    norm = text.lower() if lowercase else text
    tokens = _TOKEN_RE.findall(norm)
    if min_token_len > 1:
        return [tok for tok in tokens if len(tok) >= min_token_len]
    return tokens


def _encode_vbyte(vals: Sequence[int]) -> bytes:
    if not vals:
        return b''
    out = bytearray()
    append = out.append
    for raw in vals:
        v = int(raw)
        if v < 0:
            raise ValueError(f'VByte requires non-negative integers, got {v}')
        while v >= 0x80:
            append((v & 0x7F) | 0x80)
            v >>= 7
        append(v)
    return bytes(out)


def _pack_fixed_bits_le(vals: Sequence[int], bitwidth: int) -> bytes:
    m = len(vals)
    if m == 0 or bitwidth == 0:
        return b''
    n_bytes = (m * bitwidth + 7) // 8
    if bitwidth == 8:
        return bytes(vals)
    if bitwidth == 16:
        return struct.pack(f'<{m}H', *vals)
    if bitwidth == 32:
        return struct.pack(f'<{m}I', *vals)
    if bitwidth == 4 and (m & 1) == 0:
        return bytes((vals[i] & 0x0F) | ((vals[i + 1] & 0x0F) << 4) for i in range(0, m, 2))
    acc = 0
    shift = 0
    for v in vals:
        acc |= int(v) << shift
        shift += bitwidth
    return acc.to_bytes(n_bytes, 'little')


def _encode_optpfd_block(vals: Sequence[int]) -> bytes:
    m = len(vals)
    if m == 0 or m > 128:
        raise ValueError(f'OptPFD block size must be in 1..128, got {m}')
    mx = max(vals)
    if mx == 0:
        return b'\x00\x00'

    max_b = mx.bit_length()
    if max_b == 32:
        best_b = 32
        best_hi_bytes = 0
        best_n_exc = 0
        best_bytes = 2 + m * 4
    else:
        best_b = max_b
        best_hi_bytes = 0
        best_n_exc = 0
        best_bytes = 2 + (m * max_b + 7) // 8

    hist = [0] * (max_b + 1)
    for v in vals:
        if v:
            hist[v.bit_length()] += 1
    suffix_exc = [0] * (max_b + 2)
    acc_e = 0
    for bw_i in range(max_b, -1, -1):
        acc_e += hist[bw_i]
        suffix_exc[bw_i] = acc_e

    max_exc = min(127, m // 4)
    for b in range(0, min(max_b, 32)):
        n_exc = suffix_exc[b + 1]
        if n_exc == 0 or n_exc > max_exc:
            continue
        hi_bytes = (max_b - b + 7) // 8
        if hi_bytes > 4:
            continue
        cand_bytes = 2 + (m * b + 7) // 8 + n_exc * (1 + hi_bytes)
        if cand_bytes < best_bytes:
            best_bytes = cand_bytes
            best_b = b
            best_hi_bytes = hi_bytes
            best_n_exc = n_exc

    if best_b == 32:
        return bytes(((3 << 5) | 31, 0)) + struct.pack(f'<{m}I', *vals)
    if best_n_exc == 0:
        return bytes((best_b & 0x1F, 0)) + _pack_fixed_bits_le(vals, best_b)

    hi_code = best_hi_bytes - 1
    hdr = bytes((((hi_code & 0x03) << 5) | (best_b & 0x1F), best_n_exc))
    if best_b > 0:
        lo_mask = (1 << best_b) - 1
        acc = 0
        shift = 0
        for v in vals:
            acc |= (v & lo_mask) << shift
            shift += best_b
        base_payload = acc.to_bytes((m * best_b + 7) // 8, 'little')
    else:
        base_payload = b''

    limit = 1 << best_b
    exc_pos = bytearray()
    exc_bytes = bytearray()
    for idx, v in enumerate(vals):
        if v >= limit:
            exc_pos.append(idx)
            exc_bytes.extend((v >> best_b).to_bytes(best_hi_bytes, 'little'))
    return hdr + base_payload + bytes(exc_pos) + bytes(exc_bytes)


def _encode_ef128_block(doc_ids: Sequence[int], base: int) -> bytes:
    m = len(doc_ids)
    if m == 0 or m > 128:
        raise ValueError(f'EF128 block size must be in 1..128, got {m}')
    rel = [d - base for d in doc_ids]
    u_span = rel[-1]
    lo_b = 0 if u_span < m else (u_span // m).bit_length() - 1
    hi_vals = [r >> lo_b for r in rel]
    hi_nbytes = (m + hi_vals[-1] + 1 + 7) // 8
    hi_buf = bytearray(hi_nbytes)
    for k, hv in enumerate(hi_vals):
        bit_pos = k + hv
        hi_buf[bit_pos >> 3] |= 1 << (bit_pos & 7)
    if lo_b > 0:
        lo_mask = (1 << lo_b) - 1
        lo_payload = _pack_fixed_bits_le([r & lo_mask for r in rel], lo_b)
    else:
        lo_payload = b''
    return bytes((0x80 | (lo_b & 0x3F), hi_nbytes)) + bytes(hi_buf) + lo_payload


def _pack_raw_u4_nibbles(vals: Sequence[int]) -> bytes:
    m = len(vals)
    if m == 0:
        return b''
    out = bytearray((m + 1) // 2)
    for i in range(0, m - 1, 2):
        out[i >> 1] = (vals[i] & 0x0F) | ((vals[i + 1] & 0x0F) << 4)
    if m & 1:
        out[-1] = vals[-1] & 0x0F
    return bytes(out)


def _encode_interleaved_term_blocks(
    docs: Sequence[int],
    tfs: Sequence[int],
    dl_norm: Sequence[float],
    *,
    k1: float,
    val_codec: str,
    block_size: int,
) -> tuple[bytes, int, int]:
    df = len(docs)
    if df == 0:
        return b'', 0, 0

    k1_f32 = _f32(k1)
    k1p1_f32 = _f32(k1 + 1.0)
    tf_norms: list[float] = []
    for d, tf in zip(docs, tfs, strict=True):
        tf_f = _f32(float(tf))
        denom = _f32(tf_f + _f32(k1_f32 * dl_norm[d]))
        tf_norms.append(_f32(_f32(tf_f * k1p1_f32) / denom) if denom > 0.0 else 0.0)

    if val_codec == 'impact_global_u8':
        scale = 255.0 / (float(k1) + 1.0)
        q_vals = [min(255, max(0, round(v * scale))) for v in tf_norms]
        max_bits = 0
    else:
        max_bits = _f16_bits(max(tf_norms))
        max_f32 = _f32_from_f16_bits(max_bits)
        if not math.isfinite(max_f32) or max_f32 <= 0.0:
            q_vals = [0] * df
            max_bits = 0
        else:
            inv_s = 15.0 / max_f32
            q_vals = [min(15, max(0, round(v * inv_s))) for v in tf_norms]

    out = bytearray()
    base = 0
    for s in range(0, df, block_size):
        e = min(df, s + block_size)
        m = e - s
        blk_docs = docs[s:e]
        blk_gaps = [blk_docs[0] - base]
        for i in range(1, m):
            blk_gaps.append(blk_docs[i] - blk_docs[i - 1] - 1)
        if m < 16:
            out.extend(_encode_vbyte(blk_gaps))
        elif m == block_size:
            cand_pfd = _encode_optpfd_block(blk_gaps)
            cand_ef = _encode_ef128_block(blk_docs, base)
            out.extend(cand_ef if len(cand_ef) <= len(cand_pfd) else cand_pfd)
        else:
            out.extend(_encode_optpfd_block(blk_gaps))

        blk_q = q_vals[s:e]
        if val_codec == 'impact_global_u8':
            out.extend(bytes(blk_q))
        else:
            out.extend(_pack_raw_u4_nibbles(blk_q))
        base = blk_docs[-1] + 1

    return bytes(out), df, max_bits


def _binary_fuse8_params(vocab_size: int) -> tuple[int, int, int]:
    if vocab_size == 0:
        return 0, 0, 0
    exp = max(3, min(18, int(math.floor(math.log(vocab_size) / math.log(3.33) + 2.25))))
    seg_len = 1 << exp
    size_factor = max(1.125, 0.875 + 0.25 * max(1.0, math.log(1_000_000.0) / math.log(max(vocab_size, 2))))
    cap = int(math.floor(vocab_size * size_factor))
    seg_count = max(1, (cap + seg_len - 1) // seg_len - 2)
    return seg_len, seg_count, (seg_count + 2) * seg_len


def _build_binary_fuse8(
    fp64_keys: Sequence[int],
    *,
    base_seed: int,
    max_attempts: int = 100,
) -> BinaryFuse8:
    v = len(fp64_keys)
    if v == 0:
        return BinaryFuse8(seed=0, segment_length=0, segment_count=0, array_length=0, fingerprints=b'')
    seg_len, seg_count, array_len = _binary_fuse8_params(v)
    seg_mask = seg_len - 1
    seg_len2 = seg_len << 1
    seg_count_len = seg_count * seg_len
    rev_h = array('Q', [0]) * v
    rev_slot = bytearray(v)

    for attempt in range(max_attempts):
        bf_seed = splitmix64((base_seed + attempt) & _MASK64)
        use_u32_cnt = False
        while True:
            t2count = array('I' if use_u32_cnt else 'B', [0]) * array_len
            t2hash = array('Q', [0]) * array_len
            overflowed = False
            for raw_k in fp64_keys:
                hv = splitmix64_finalize((int(raw_k) ^ bf_seed) & _MASK64)
                s0 = (hv * seg_count_len) >> 64
                s1 = (s0 + seg_len) ^ ((hv >> 18) & seg_mask)
                s2 = (s0 + seg_len2) ^ (hv & seg_mask)
                if not use_u32_cnt and (t2count[s0] == 255 or t2count[s1] == 255 or t2count[s2] == 255):
                    overflowed = True
                    break
                t2count[s0] += 1
                t2hash[s0] ^= hv
                t2count[s1] += 1
                t2hash[s1] ^= hv
                t2count[s2] += 1
                t2hash[s2] ^= hv
            if overflowed:
                use_u32_cnt = True
                continue
            break

        alone = array('I')
        for i in range(array_len):
            if t2count[i] == 1:
                alone.append(i)
        stack_sz = 0
        while alone:
            i = alone.pop()
            if t2count[i] != 1:
                continue
            hv = t2hash[i]
            s0 = (hv * seg_count_len) >> 64
            s1 = (s0 + seg_len) ^ ((hv >> 18) & seg_mask)
            s2 = (s0 + seg_len2) ^ (hv & seg_mask)
            found = 0 if i == s0 else (1 if i == s1 else 2)
            rev_h[stack_sz] = hv
            rev_slot[stack_sz] = found
            stack_sz += 1
            for slot in (s0, s1, s2):
                c = t2count[slot] - 1
                t2count[slot] = c
                t2hash[slot] ^= hv
                if slot != i and c == 1:
                    alone.append(slot)

        if stack_sz != v:
            continue

        fp = bytearray(array_len)
        for k in range(v - 1, -1, -1):
            hv = rev_h[k]
            found = rev_slot[k]
            s0 = (hv * seg_count_len) >> 64
            s1 = (s0 + seg_len) ^ ((hv >> 18) & seg_mask)
            s2 = (s0 + seg_len2) ^ (hv & seg_mask)
            f8 = (hv ^ (hv >> 32)) & 0xFF
            if found == 0:
                fp[s0] = f8 ^ fp[s1] ^ fp[s2]
            elif found == 1:
                fp[s1] = f8 ^ fp[s0] ^ fp[s2]
            else:
                fp[s2] = f8 ^ fp[s0] ^ fp[s1]

        return BinaryFuse8(
            seed=bf_seed,
            segment_length=seg_len,
            segment_count=seg_count,
            array_length=array_len,
            fingerprints=bytes(fp),
        )

    raise RuntimeError(f'BinaryFuse8 failed to peel {v} keys after {max_attempts} attempts')


def _select_collision_free_seed(
    vocab_utf8: Sequence[bytes],
    initial_seed: int,
    *,
    max_seed_bumps: int = 128,
) -> tuple[int, list[int]]:
    seed = int(initial_seed) & _MASK64
    v = len(vocab_utf8)
    for _ in range(max_seed_bumps):
        k0, k1 = derive_hash_keys(seed)
        fps: list[int] = []
        seen: set[int] = set()
        collided = False
        for raw in vocab_utf8:
            fp = siphash24_64(k0, k1, raw)
            if fp == 0:
                fp = 1
            if fp in seen:
                collided = True
                break
            seen.add(fp)
            fps.append(fp)
        if not collided and len(fps) == v:
            return seed, fps
        seed = (seed + 1) & _MASK64
    raise RuntimeError(f'Failed to find collision-free FSHI0001 hashSeed after {max_seed_bumps} bumps')


def _pack_c2hb_bucket(
    entries: Sequence[tuple[int, bool, int, bytes]],
    *,
    bucket_bytes: int,
    overflow_hint: int = 0,
) -> bytes:
    sorted_entries = sorted(entries, key=lambda e: e[0])
    n_slots = len(sorted_entries)
    dir_end = C2HB_HEADER_SIZE + n_slots * C2HB_SLOT_SIZE
    payload_total = sum(len(e[3]) for e in sorted_entries)
    used_bytes = dir_end + payload_total
    if used_bytes > bucket_bytes:
        raise ValueError(f'C2HB bucket overflow: used={used_bytes} > bucket_bytes={bucket_bytes}')

    buf = bytearray(bucket_bytes)
    cursor = bucket_bytes
    for i, (fp64, is_ext_ptr, idf_bits, payload) in enumerate(sorted_entries):
        if i > 0 and fp64 == sorted_entries[i - 1][0]:
            raise ValueError(f'Duplicate fp64 0x{fp64:016x} in C2HB bucket')
        plen = len(payload)
        cursor -= plen
        if cursor < dir_end:
            raise ValueError('C2HB bucket slot/payload overlap')
        if plen > 0:
            buf[cursor:cursor + plen] = payload
        off_flag = (cursor & C2HB_OFFSET_MASK) | (C2HB_EXT_PTR_FLAG if is_ext_ptr else 0)
        struct.pack_into(
            '<QHHH',
            buf,
            C2HB_HEADER_SIZE + i * C2HB_SLOT_SIZE,
            fp64 & _MASK64,
            off_flag,
            plen,
            idf_bits & 0xFFFF,
        )

    struct.pack_into('<4sHHI', buf, 0, C2HB_BUCKET_MAGIC, n_slots, used_bytes, int(overflow_hint))
    crc = crc32c(memoryview(buf)[16:], crc32c(memoryview(buf)[:12]))
    struct.pack_into('<I', buf, 12, crc)
    return bytes(buf)


def _write_atomic_bytes(path: Path, payload: bytes | bytearray) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return len(payload)


def pack_sparse_hash_inline_streaming(
    documents: Iterable[str],
    out_dir: str | Path,
    *,
    val_codec: str = 'impact_global_u8',
    hot_head_size: int = DEFAULT_HOT_HEAD_SIZE,
    bucket_bytes: int = DEFAULT_BUCKET_BYTES,
    inline_cap_bytes: int = DEFAULT_INLINE_CAP_BYTES,
    alpha_target: float = DEFAULT_ALPHA_TARGET,
    k1: float = 1.5,
    b: float = 0.75,
    lowercase: bool = True,
    min_token_len: int = 1,
    tokenizer: str = 'plain',
    block_size: int = DEFAULT_BLOCK_SIZE,
    hash_seed: int = DEFAULT_HASH_SEED,
    meta_filename: str = 'sparse_hi.meta.bin',
    buckets_filename: str = 'sparse_hi.buckets.bin',
    ext_filename: str = 'sparse_hi.ext.bin',
    tmp_dir: Path | None = None,
) -> HashInlineBuildStats:
    """Build a ``FSHI0001`` split sparse directory using pure Python stdlib."""
    del tmp_dir  # Kept for signature parity; postings fit in compact typed arrays.
    bb, cap, alpha, bs, req_hot = _validate_config(
        bucket_bytes=bucket_bytes,
        inline_cap_bytes=inline_cap_bytes,
        alpha_target=alpha_target,
        val_codec=val_codec,
        block_size=block_size,
        hot_head_size=hot_head_size,
        tokenizer=tokenizer,
    )
    meta_fname = _validate_filename(meta_filename, 'meta_filename')
    buckets_fname = _validate_filename(buckets_filename, 'buckets_filename')
    ext_fname = _validate_filename(ext_filename, 'ext_filename')
    if len({meta_fname, buckets_fname, ext_fname}) != 3:
        raise ValueError('meta_filename, buckets_filename, and ext_filename must be distinct')

    doc_lengths = array('I')
    term_to_id: dict[str, int] = {}
    raw_terms: list[str] = []
    term_docs: list[array] = []
    term_tfs: list[array] = []
    nnz = 0
    total_tokens = 0
    for doc_idx, text in enumerate(documents):
        if doc_idx > _MAX_U32:
            raise ValueError('FSHI0001 document count exceeds uint32 range')
        tokens = _tokenize_plain(text, lowercase=bool(lowercase), min_token_len=int(min_token_len))
        doc_len = len(tokens)
        doc_lengths.append(doc_len)
        total_tokens += doc_len
        for tok, tf in Counter(tokens).items():
            tid = term_to_id.get(tok)
            if tid is None:
                tid = len(raw_terms)
                term_to_id[tok] = tid
                raw_terms.append(tok)
                term_docs.append(array('I'))
                term_tfs.append(array('I'))
            term_docs[tid].append(doc_idx)
            term_tfs[tid].append(tf)
            nnz += 1

    num_docs = len(doc_lengths)
    vocab_size = len(raw_terms)
    vocab_utf8 = [term.encode('utf-8') for term in raw_terms]
    sorted_docs = term_docs
    sorted_tfs = term_tfs
    term_dfs = [len(d) for d in sorted_docs]
    del term_to_id, raw_terms

    eff_avgdl = (total_tokens / num_docs) if num_docs > 0 else 0.0
    if eff_avgdl > 0.0 and num_docs > 0:
        one_minus_b = _f32(1.0 - b)
        b_f32 = _f32(b)
        avgdl_f32 = _f32(eff_avgdl)
        dl_norm = [_f32(one_minus_b + _f32(b_f32 * _f32(_f32(float(dl)) / avgdl_f32))) for dl in doc_lengths]
    else:
        dl_norm = [1.0] * num_docs

    if num_docs > 0 and vocab_size > 0:
        n_f = float(num_docs)
        idfs_f16_bits = [
            _f16_bits(_f32(math.log1p((n_f - float(df) + 0.5) / (float(df) + 0.5))))
            for df in term_dfs
        ]
    else:
        idfs_f16_bits = [0] * vocab_size

    eff_hash_seed, fp64_list = _select_collision_free_seed(vocab_utf8, hash_seed)
    fuse8 = _build_binary_fuse8(fp64_list, base_seed=splitmix64(eff_hash_seed))

    eff_hot = min(req_hot, vocab_size)
    order_by_df = sorted(range(vocab_size), key=lambda tid: (-term_dfs[tid], tid))
    hot_tids = order_by_df[:eff_hot]
    tail_tids = order_by_df[eff_hot:]

    ext_stream = bytearray()
    hot_records: list[tuple[int, int, int, int, int, int]] = []
    for tid in hot_tids:
        blocks_b, df, max_bits = _encode_interleaved_term_blocks(
            sorted_docs[tid], sorted_tfs[tid], dl_norm, k1=k1, val_codec=val_codec, block_size=bs,
        )
        ext_off = len(ext_stream)
        ext_stream.extend(blocks_b)
        hot_records.append((fp64_list[tid], ext_off, len(blocks_b), df, idfs_f16_bits[tid], max_bits))
    hot_records.sort(key=lambda r: r[0])

    hot_fp64 = struct.pack(f'<{eff_hot}Q', *(r[0] for r in hot_records)) if eff_hot else b''
    hot_ext_off = struct.pack(f'<{eff_hot}Q', *(r[1] for r in hot_records)) if eff_hot else b''
    hot_ext_len = struct.pack(f'<{eff_hot}I', *(r[2] for r in hot_records)) if eff_hot else b''
    hot_df = struct.pack(f'<{eff_hot}I', *(r[3] for r in hot_records)) if eff_hot else b''
    hot_idf_f16 = struct.pack(f'<{eff_hot}H', *(r[4] for r in hot_records)) if eff_hot else b''
    hot_impact_max_f16 = (
        (struct.pack(f'<{eff_hot}H', *(r[5] for r in hot_records)) if eff_hot else b'')
        if val_codec == 'impact_perterm_u4'
        else None
    )

    tail_items: list[tuple[int, bytes, bool, int, bytes]] = []
    inline_terms = 0
    ext_ptr_terms = 0
    for tid in tail_tids:
        blocks_b, df, max_bits = _encode_interleaved_term_blocks(
            sorted_docs[tid], sorted_tfs[tid], dl_norm, k1=k1, val_codec=val_codec, block_size=bs,
        )
        if val_codec == 'impact_global_u8':
            inline_payload = _U32_PACK(df) + blocks_b
        else:
            inline_payload = _U32_U16_PACK(df, max_bits) + blocks_b
        if len(inline_payload) <= cap:
            inline_terms += 1
            tail_items.append((fp64_list[tid], vocab_utf8[tid], False, idfs_f16_bits[tid], inline_payload))
        else:
            ext_ptr_terms += 1
            ext_off = len(ext_stream)
            ext_stream.extend(blocks_b)
            if val_codec == 'impact_global_u8':
                ptr_payload = _EXT_PTR_U8_PACK(ext_off, len(blocks_b), df)
            else:
                ptr_payload = _EXT_PTR_U4_PACK(ext_off, len(blocks_b), df, max_bits)
            tail_items.append((fp64_list[tid], vocab_utf8[tid], True, idfs_f16_bits[tid], ptr_payload))

    usable_per_bucket = bb - C2HB_HEADER_SIZE
    total_tail_bytes = sum(C2HB_SLOT_SIZE + len(item[4]) for item in tail_items)
    if not tail_items:
        num_buckets = 0
        buckets_blob = b''
        realized_alpha = 0.0
        h1_placed = h2_placed = overflow_placed = max_overflow_hint = 0
    else:
        tail_items.sort(key=lambda item: (-(C2HB_SLOT_SIZE + len(item[4])), item[0]))
        num_buckets = max(1, math.ceil(total_tail_bytes / (alpha * usable_per_bucket)))
        hk0, hk1 = derive_hash_keys(eff_hash_seed)
        k0_h1, k1_h1 = hk0 ^ 1, hk1 ^ _H1_KEY_MIX
        k0_h2, k1_h2 = hk0 ^ 2, hk1 ^ _H2_KEY_MIX
        tail_h1_raw = [siphash24_64(k0_h1, k1_h1, item[1]) for item in tail_items]
        tail_h2_raw = [siphash24_64(k0_h2, k1_h2, item[1]) for item in tail_items]

        while True:
            rem = [usable_per_bucket] * num_buckets
            bucket_entries: list[list[tuple[int, bool, int, bytes]]] = [[] for _ in range(num_buckets)]
            overflow_hints = [0] * num_buckets
            h1_placed = h2_placed = overflow_placed = 0
            fit_ok = True
            for idx, (fp64, _raw_term, is_ext, idf_bits, payload) in enumerate(tail_items):
                cost = C2HB_SLOT_SIZE + len(payload)
                b1 = tail_h1_raw[idx] % num_buckets
                if num_buckets == 1:
                    b2 = 0
                else:
                    h2_r = tail_h2_raw[idx]
                    b2 = h2_r % num_buckets
                    if b2 == b1:
                        b2 = (b1 + 1 + (h2_r // num_buckets) % (num_buckets - 1)) % num_buckets
                if rem[b1] >= cost:
                    rem[b1] -= cost
                    bucket_entries[b1].append((fp64, is_ext, idf_bits, payload))
                    h1_placed += 1
                elif num_buckets > 1 and rem[b2] >= cost:
                    rem[b2] -= cost
                    bucket_entries[b2].append((fp64, is_ext, idf_bits, payload))
                    h2_placed += 1
                else:
                    placed = False
                    for step in range(1, num_buckets):
                        cand = (b1 + step) % num_buckets
                        if rem[cand] >= cost:
                            rem[cand] -= cost
                            bucket_entries[cand].append((fp64, is_ext, idf_bits, payload))
                            if step > overflow_hints[b1]:
                                overflow_hints[b1] = step
                            overflow_placed += 1
                            placed = True
                            break
                    if not placed:
                        fit_ok = False
                        break
            if fit_ok:
                break
            num_buckets = max(num_buckets + 1, math.ceil(num_buckets * 1.08))

        max_overflow_hint = max(overflow_hints) if overflow_hints else 0
        realized_alpha = total_tail_bytes / (num_buckets * usable_per_bucket)
        buckets_buf = bytearray(num_buckets * bb)
        for bi in range(num_buckets):
            buckets_buf[bi * bb:(bi + 1) * bb] = _pack_c2hb_bucket(
                bucket_entries[bi], bucket_bytes=bb, overflow_hint=overflow_hints[bi],
            )
        buckets_blob = bytes(buckets_buf)

    sections: dict[str, bytes] = {
        'hot_fp64_u64': hot_fp64,
        'hot_ext_offset_u64': hot_ext_off,
        'hot_ext_len_u32': hot_ext_len,
        'hot_df_u32': hot_df,
        'hot_idf_f16': hot_idf_f16,
        'binary_fuse8_u8': fuse8.fingerprints,
    }
    if hot_impact_max_f16 is not None:
        sections['hot_impact_max_f16'] = hot_impact_max_f16

    base_header: dict[str, Any] = {
        'schemaVersion': FSHI_V1_SCHEMA_VERSION,
        'numDocs': num_docs,
        'vocabSize': vocab_size,
        'nnz': nnz,
        'hotHeadSize': eff_hot,
        'bucketBytes': bb,
        'inlineCapBytes': cap,
        'alphaTarget': alpha,
        'placementPolicy': PLACEMENT_POLICY,
        'numBuckets': num_buckets,
        'valCodec': val_codec,
        'k1': float(k1),
        'b': float(b),
        'avgdl': float(eff_avgdl),
        'lowercase': bool(lowercase),
        'minTokenLen': int(min_token_len),
        'blockSize': int(bs),
        'hashSeed': _format_u64_hex(eff_hash_seed),
        'binaryFuse8': {
            'seed': _format_u64_hex(fuse8.seed),
            'segmentLength': int(fuse8.segment_length),
            'segmentCount': int(fuse8.segment_count),
            'arrayLength': int(fuse8.array_length),
        },
        'bucketsExternal': buckets_fname,
        'bucketsBytes': len(buckets_blob),
        'extPostingsExternal': ext_fname,
        'extPostingsBaseOffset': 0,
        'extPostingsBytes': len(ext_stream),
    }
    meta_bytes = _serialize_sectioned(FSHI_V1_MAGIC, base_header, sections)

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    buckets_bytes = _write_atomic_bytes(out_path / buckets_fname, buckets_blob)
    ext_bytes = _write_atomic_bytes(out_path / ext_fname, ext_stream)
    meta_bytes_len = _write_atomic_bytes(out_path / meta_fname, meta_bytes)
    n_tail = len(tail_items)
    return HashInlineBuildStats(
        num_docs=num_docs,
        vocab_size=vocab_size,
        nnz=nnz,
        hot_head_size=eff_hot,
        tail_terms=n_tail,
        inline_terms=inline_terms,
        ext_ptr_terms=ext_ptr_terms,
        num_buckets=num_buckets,
        bucket_bytes=bb,
        inline_cap_bytes=cap,
        alpha_target=alpha,
        realized_alpha=realized_alpha,
        h1_placed=h1_placed,
        h2_placed=h2_placed,
        overflow_placed=overflow_placed,
        max_overflow_hint=max_overflow_hint,
        seq_q_tail_rate=((h2_placed + overflow_placed) / n_tail) if n_tail > 0 else 0.0,
        meta_bytes=meta_bytes_len,
        buckets_bytes=buckets_bytes,
        ext_postings_bytes=ext_bytes,
        hash_seed=eff_hash_seed,
        val_codec=val_codec,
    )

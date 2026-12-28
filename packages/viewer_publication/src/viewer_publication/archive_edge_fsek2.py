"""Pure-stdlib Range-pageable binary ``FSEK0002`` shard writer matching ``fast-search``.

Implements byte-exact ``FSEK0002`` sectioned metadata (PtrHash pilot-displaced MPHF + 12-bit
inline fingerprint + ``FSEK0001``-identical LenMask/p1/p2/p3 compact filters) and fixed
``4096 B`` ``FSP2`` slotted pages (Castagnoli CRC32C, varint records, optional ``ext.bin``)
with zero dependency on ``fast_search`` or ``numpy``.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
import json
import math
import re
import struct
from typing import Any
import unicodedata

FSEK_V2_MAGIC = b'FSEK0002'
FSEK_V2_SCHEMA_VERSION = '2'
FSEK2_PAGE_MAGIC = b'FSP2'
FSEK2_PAGE_BYTES = 4096
FSEK2_PAGE_HDR_STRUCT = struct.Struct('<4sHHI')
FSEK2_PAGE_HDR_SIZE = FSEK2_PAGE_HDR_STRUCT.size
FSEK2_PART_STRUCT = struct.Struct('<QQIIII')
FSEK2_EXT_PTR_STRUCT = struct.Struct('<BQI')
FSEK2_DEFAULT_PARTITION_KEYS = 16_384
FSEK2_DEFAULT_LAMBDA = 2.8
FSEK2_DEFAULT_ALPHA = 0.88
FSEK2_MAX_PART_ATTEMPTS = 64
FSEK2_MAX_SLOTS_PER_PAGE = 1024
FSEK2_FP12_MASK = 0x0FFF
FSEK2_SLOT_IDX_MASK = 0x03FF
FSEK2_MAX_PAGE_ID_6B = (1 << 26) - 2
FSEK2_DEFAULT_HASH_SEED = 0x5A17_C0DE_1234_5678
FSEK2_ALIGN = 64

_MASK64 = 0xFFFF_FFFF_FFFF_FFFF
_SIP_V0 = 0x736F_6D65_7073_6575
_SIP_V1 = 0x646F_7261_6E64_6F6D
_SIP_V2 = 0x6C79_6765_6E65_7261
_SIP_V3 = 0x7465_6462_7974_6573
_SALT_PART = 0xD6E8_FEB8_6659_FD93
_SALT_BUCKET = 0xA076_1D64_78BD_642F
_SALT_SLOT = 0xE703_7ED1_A0B4_28DB
_SALT_FP12 = 0x8EBC_6AF0_9C88_C6E3
_PILOT_MUL = 0x9E37_79B9_7F4A_7C15
_FSEK_NORM_PREFIX = b'N\x00'
_FSEK_COMP_PREFIX = b'C\x00'
_FSEK_LENMASK_SLOTS = 131_072
_FSEK_LENMASK_MASK = _FSEK_LENMASK_SLOTS - 1
_FSEK_P1_BYTES = 32
_FSEK_P2_BYTES = 8_192
_FSEK_P3_MASK = 262_144 - 1
_FSEK_P3_BYTES = 262_144 // 8
_FSEK_LM_SALT0 = 0xA5A5_A5A5_A5A5_A5A5
_FSEK_LM_SALT1 = 0x5A5A_5A5A_5A5A_5A5A
_FSEK_P3_SALT0 = 0x3C3C_3C3C_3C3C_3C3C
_FSEK_P3_SALT1 = 0xC3C3_C3C3_C3C3_C3C3

_REC_FLAG_COMPACT = 0x01
_REC_FLAG_SINGLE_CANON_SAME = 0x02
_REC_FLAG_BOTH_DOMAINS = 0x04
_REC_FLAG_COMP_DERIVABLE = 0x08
_REC_FLAG_EXT_PTR = 0x80
_ENT_FLAG_ALIAS = 0x01
_ENT_FLAG_HAS_SCOPE = 0x02
_ENT_FLAG_ORIG_EQ_KEY = 0x04

_SEP_RE = re.compile(r'[\W_]+', re.UNICODE)
_ASCII_NORM_TABLE = str.maketrans(
    {c: (' ' if not (48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122) else (c + 32 if 65 <= c <= 90 else c)) for c in range(128)}
)


def _align64(offset: int) -> int:
    rem = offset % FSEK2_ALIGN
    return offset if rem == 0 else offset + (FSEK2_ALIGN - rem)


def _rotl64(x: int, b: int) -> int:
    return ((x << b) | (x >> (64 - b))) & _MASK64


def splitmix64_finalize(z: int) -> int:
    v = z & _MASK64
    v = ((v ^ (v >> 30)) * 0xBF58_476D_1CE4_E5B9) & _MASK64
    v = ((v ^ (v >> 27)) * 0x94D0_49BB_1331_11EB) & _MASK64
    return (v ^ (v >> 31)) & _MASK64


def splitmix64(x: int) -> int:
    return splitmix64_finalize((x + 0x9E37_79B9_7F4A_7C15) & _MASK64)


def derive_hash_keys(seed: int) -> tuple[int, int]:
    s = seed & _MASK64
    return (s ^ _SIP_V0) & _MASK64, (splitmix64(s) ^ _SIP_V1) & _MASK64


def siphash24_64(k0: int, k1: int, data: bytes) -> int:
    v0 = (_SIP_V0 ^ k0) & _MASK64
    v1 = (_SIP_V1 ^ k1) & _MASK64
    v2 = (_SIP_V2 ^ k0) & _MASK64
    v3 = (_SIP_V3 ^ k1) & _MASK64

    def _round() -> None:
        nonlocal v0, v1, v2, v3
        v0 = (v0 + v1) & _MASK64
        v1 = _rotl64(v1, 13) ^ v0
        v0 = _rotl64(v0, 32)
        v2 = (v2 + v3) & _MASK64
        v3 = _rotl64(v3, 16) ^ v2
        v0 = (v0 + v3) & _MASK64
        v3 = _rotl64(v3, 21) ^ v0
        v2 = (v2 + v1) & _MASK64
        v1 = _rotl64(v1, 17) ^ v2
        v2 = _rotl64(v2, 32)

    n = len(data)
    n8 = n - (n % 8)
    for off in range(0, n8, 8):
        m = int.from_bytes(data[off:off + 8], 'little')
        v3 ^= m
        _round()
        _round()
        v0 ^= m
    last = (n & 0xFF) << 56
    for i in range(n - 1, n8 - 1, -1):
        last |= data[i] << ((i - n8) * 8)
    v3 ^= last
    _round()
    _round()
    v0 ^= last
    v2 ^= 0xFF
    for _ in range(4):
        _round()
    return (v0 ^ v1 ^ v2 ^ v3) & _MASK64


def normalize_exact_key(text: str) -> str:
    s = str(text or '')
    if s.isascii():
        return '-'.join(s.translate(_ASCII_NORM_TABLE).split())
    folded = unicodedata.normalize('NFKC', s).casefold()
    return _SEP_RE.sub('-', folded).strip('-')


def _encode_varint(n: int, out: bytearray) -> None:
    v = int(n)
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)


def _pilot_mix(pilot: int, part_seed: int) -> int:
    return splitmix64_finalize(((pilot * _PILOT_MUL) ^ part_seed) & _MASK64)


def _derive_hashes(k0: int, k1: int, domain_key: bytes) -> tuple[int, int, int, int]:
    h = siphash24_64(k0, k1, domain_key)
    return (
        splitmix64_finalize(h ^ _SALT_PART),
        splitmix64_finalize(h ^ _SALT_BUCKET),
        splitmix64_finalize(h ^ _SALT_SLOT),
        splitmix64_finalize(h ^ _SALT_FP12) & FSEK2_FP12_MASK,
    )


def _lenmask_bits_range(lo_l: int, hi_l: int) -> int:
    lo = max(1, lo_l)
    hi = min(16, hi_l)
    if lo > hi:
        return 0
    return ((1 << hi) - 1) ^ ((1 << (lo - 1)) - 1)


def _build_compact_filters(comp_keys: Iterable[bytes], *, lm_k0: int, lm_k1: int, p3_k0: int, p3_k1: int) -> tuple[bytes, bytes, bytes, bytes]:
    lenmask = [0] * _FSEK_LENMASK_SLOTS
    p1 = bytearray(_FSEK_P1_BYTES)
    p2 = bytearray(_FSEK_P2_BYTES)
    p3 = bytearray(_FSEK_P3_BYTES)
    seen_lm: dict[bytes, int] = {}
    seen_p3: set[bytes] = set()
    for cb in comp_keys:
        c_chars = len(cb.decode('utf-8'))
        if c_chars < 2:
            continue
        nb = len(cb)
        b0 = cb[0]
        p1[b0 >> 3] |= 1 << (b0 & 7)
        idx2 = (b0 << 8) | cb[1]
        p2[idx2 >> 3] |= 1 << (idx2 & 7)
        if b0 < 0x80:
            pref1 = cb[:1]
            seen_lm[pref1] = seen_lm.get(pref1, 0) | _lenmask_bits_range(2, c_chars)
        pref2 = cb[:2]
        if nb == 2:
            seen_lm[pref2] = seen_lm.get(pref2, 0) | _lenmask_bits_range(1, 1)
        elif (cb[2] & 0xC0) != 0x80:
            lead2 = (1 if (cb[0] & 0xC0) != 0x80 else 0) + (1 if (cb[1] & 0xC0) != 0x80 else 0)
            seen_lm[pref2] = seen_lm.get(pref2, 0) | _lenmask_bits_range(2, c_chars - lead2 + 1)
        if nb >= 3:
            pref3 = cb[:3]
            seen_p3.add(pref3)
            lead3 = sum(1 for byte in pref3 if (byte & 0xC0) != 0x80)
            seen_lm[pref3] = seen_lm.get(pref3, 0) | _lenmask_bits_range(1, max(1, c_chars - lead3 + 1))
    for pref, bits in seen_lm.items():
        lenmask[siphash24_64(lm_k0, lm_k1, pref) & _FSEK_LENMASK_MASK] |= bits
    for pref3 in seen_p3:
        idx3 = siphash24_64(p3_k0, p3_k1, pref3) & _FSEK_P3_MASK
        p3[idx3 >> 3] |= 1 << (idx3 & 7)
    lm_bytes = struct.pack(f'<{_FSEK_LENMASK_SLOTS}H', *lenmask)
    return lm_bytes, bytes(p1), bytes(p2), bytes(p3)


def _encode_record(
    *,
    is_compact: bool,
    both_domains: bool,
    comp_derivable: bool = False,
    key_utf8: bytes,
    entries: Sequence[tuple[int, int, int, bytes]],
) -> bytes:
    buf = bytearray()
    if len(entries) == 1 and entries[0][1] == 0 and entries[0][2] == 0 and entries[0][3] == key_utf8:
        flags = _REC_FLAG_SINGLE_CANON_SAME
        if is_compact:
            flags |= _REC_FLAG_COMPACT
        if both_domains:
            flags |= _REC_FLAG_BOTH_DOMAINS
        if comp_derivable:
            flags |= _REC_FLAG_COMP_DERIVABLE
        buf.append(flags)
        _encode_varint(len(key_utf8), buf)
        buf.extend(key_utf8)
        _encode_varint(entries[0][0], buf)
        return bytes(buf)
    flags = (_REC_FLAG_COMPACT if is_compact else 0) | (_REC_FLAG_BOTH_DOMAINS if both_domains else 0) | (_REC_FLAG_COMP_DERIVABLE if comp_derivable else 0)
    buf.append(flags)
    _encode_varint(len(key_utf8), buf)
    buf.extend(key_utf8)
    _encode_varint(len(entries), buf)
    for doc_idx, kind_u8, scope_id, orig_utf8 in entries:
        same = orig_utf8 == key_utf8
        ef = (_ENT_FLAG_ALIAS if kind_u8 else 0) | (_ENT_FLAG_HAS_SCOPE if scope_id else 0) | (_ENT_FLAG_ORIG_EQ_KEY if same else 0)
        buf.append(ef)
        _encode_varint(doc_idx, buf)
        if scope_id:
            _encode_varint(scope_id, buf)
        if not same:
            _encode_varint(len(orig_utf8), buf)
            buf.extend(orig_utf8)
    return bytes(buf)


def _build_partition_mphf(
    items: list[tuple[int, int, int, int, int]],
    *,
    base_seed: int,
    part_idx: int,
) -> tuple[int, int, int, bytes, list[tuple[int, int, int, int]]]:
    n = len(items)
    if n == 0:
        return base_seed, 0, 0, b'', []
    n_buckets = max(1, int(math.ceil(n / FSEK2_DEFAULT_LAMBDA)))
    base_slots = max(n, int(math.ceil(n / FSEK2_DEFAULT_ALPHA)))
    for attempt in range(FSEK2_MAX_PART_ATTEMPTS):
        eff_alpha = FSEK2_DEFAULT_ALPHA if attempt < 8 else (0.85 if attempt < 16 else (0.78 if attempt < 24 else 0.70))
        n_slots = max(base_slots, int(math.ceil(n / eff_alpha)))
        part_seed = splitmix64_finalize(
            (base_seed ^ ((part_idx * 0x9E37_79B9_7F4A_7C15) & _MASK64) ^ ((attempt * 0xBF58_476D_1CE4_E5B9) & _MASK64)) & _MASK64
        )
        buckets: list[list[tuple[int, int, int, int]]] = [[] for _ in range(n_buckets)]
        for h_bkt, h_slot, fp12, pid, sidx in items:
            hb = h_bkt if attempt == 0 else splitmix64_finalize(h_bkt ^ part_seed)
            hs = h_slot if attempt == 0 else splitmix64_finalize(h_slot ^ part_seed)
            buckets[(hb * n_buckets) >> 64].append((hs, fp12, pid, sidx))
        order = sorted(range(n_buckets), key=lambda bi: len(buckets[bi]), reverse=True)
        pilots = bytearray(n_buckets)
        occupied = bytearray(n_slots)
        placed: list[tuple[int, int, int, int]] = []
        failed = False
        for bi in order:
            b_items = buckets[bi]
            if not b_items:
                continue
            found = -1
            for p in range(256):
                pm = _pilot_mix(p, part_seed)
                cands: list[int] = []
                ok = True
                for hs, _fp12, _pid, _sidx in b_items:
                    s = ((hs ^ pm) * n_slots) >> 64
                    if occupied[s] or s in cands:
                        ok = False
                        break
                    cands.append(s)
                if ok:
                    for s, (_hs, fp12, pid, sidx) in zip(cands, b_items, strict=True):
                        occupied[s] = 1
                        placed.append((s, fp12, pid, sidx))
                    found = p
                    break
            if found < 0:
                failed = True
                break
            pilots[bi] = found
        if not failed:
            return part_seed, n_buckets, n_slots, bytes(pilots), placed
    raise RuntimeError(f'PtrHash partition {part_idx} failed to converge (n={n})')


def _serialize_sectioned(magic: bytes, base_header: Mapping[str, Any], sections: Mapping[str, bytes]) -> bytes:
    sec_meta: dict[str, dict[str, int]] = {}
    hdr_bytes = b''
    for _ in range(10):
        cand = dict(base_header)
        cand['sections'] = sec_meta
        hdr_bytes = json.dumps(cand, sort_keys=True, separators=(',', ':')).encode('utf-8')
        cursor = _align64(16 + len(hdr_bytes))
        next_meta: dict[str, dict[str, int]] = {}
        for name, data in sections.items():
            off = _align64(cursor)
            next_meta[name] = {'offset': off, 'nbytes': len(data)}
            cursor = off + len(data)
        if next_meta == sec_meta:
            break
        sec_meta = next_meta
    else:
        raise RuntimeError('Sectioned container header fixpoint failed')
    total = max((m['offset'] + m['nbytes'] for m in sec_meta.values()), default=_align64(16 + len(hdr_bytes)))
    out = bytearray(total)
    out[:8] = magic
    struct.pack_into('<Q', out, 8, len(hdr_bytes))
    out[16:16 + len(hdr_bytes)] = hdr_bytes
    for name, data in sections.items():
        off = sec_meta[name]['offset']
        out[off:off + len(data)] = data
    return bytes(out)


def encode_fsek2_shard(
    entries: Sequence[Mapping[str, Any]],
    *,
    num_docs: int,
    pages_filename: str,
    ext_filename: str,
    crc32c_fn: Any,
    seed: int = FSEK2_DEFAULT_HASH_SEED,
) -> tuple[bytes, bytes, bytes | None, int]:
    """Build byte-exact ``(meta_bytes, pages_bytes, ext_bytes_or_none, num_keys)`` for one shard."""
    norm_sets: dict[bytes, set[tuple[int, int, int, bytes]]] = defaultdict(set)
    comp_sets: dict[bytes, set[tuple[int, int, int, bytes]]] = defaultdict(set)
    norms_by_comp: dict[bytes, set[bytes]] = defaultdict(set)
    max_compact_len = 0
    max_query_tokens = 1
    for entry in entries:
        doc_idx = int(entry['node_id'])
        raw_lookup = str(entry['lookup_key'])
        raw_orig = str(entry.get('node_key') or raw_lookup)
        norm = normalize_exact_key(raw_lookup)
        comp = norm.replace('-', '')
        if not comp:
            continue
        nb = norm.encode('utf-8')
        cb = comp.encode('utf-8')
        ob = raw_orig.encode('utf-8')
        max_compact_len = max(max_compact_len, len(comp))
        max_query_tokens = max(max_query_tokens, len(norm.split('-')))
        rec_item = (doc_idx, 0, 0, ob)
        norm_sets[nb].add(rec_item)
        comp_sets[cb].add(rec_item)
        norms_by_comp[cb].add(nb)
    norm_map = {k: sorted(v) for k, v in norm_sets.items()}
    comp_map = {k: sorted(v) for k, v in comp_sets.items()}

    pages_out = bytearray()
    ext_out = bytearray()
    cur_page = bytearray(FSEK2_PAGE_BYTES)
    free_end = FSEK2_PAGE_BYTES
    slot_offs: list[int] = []
    num_pages = 0

    def _flush_page() -> None:
        nonlocal cur_page, free_end, num_pages
        if not slot_offs:
            return
        FSEK2_PAGE_HDR_STRUCT.pack_into(cur_page, 0, FSEK2_PAGE_MAGIC, len(slot_offs), free_end, 0)
        for i, off in enumerate(slot_offs):
            struct.pack_into('<H', cur_page, FSEK2_PAGE_HDR_SIZE + i * 2, off)
        crc = crc32c_fn(bytes(cur_page[:8]) + b'\x00\x00\x00\x00' + bytes(cur_page[12:]))
        struct.pack_into('<I', cur_page, 8, crc)
        pages_out.extend(cur_page)
        num_pages += 1
        cur_page = bytearray(FSEK2_PAGE_BYTES)
        free_end = FSEK2_PAGE_BYTES
        slot_offs.clear()

    def _append_rec(rec: bytes) -> tuple[int, int]:
        nonlocal free_end
        max_inline = FSEK2_PAGE_BYTES - FSEK2_PAGE_HDR_SIZE - 2
        if len(rec) > max_inline:
            eoff = len(ext_out)
            ext_out.extend(rec)
            payload = FSEK2_EXT_PTR_STRUCT.pack(_REC_FLAG_EXT_PTR, eoff, len(rec))
        else:
            payload = rec
        dir_end = FSEK2_PAGE_HDR_SIZE + len(slot_offs) * 2
        if slot_offs and (dir_end + len(payload) + 2 > free_end or len(slot_offs) >= FSEK2_MAX_SLOTS_PER_PAGE):
            _flush_page()
        free_end -= len(payload)
        cur_page[free_end:free_end + len(payload)] = payload
        sidx = len(slot_offs)
        slot_offs.append(free_end)
        return num_pages, sidx

    domain_items: list[tuple[bytes, int, int]] = []
    aliased_comp: set[bytes] = set()
    shared = 0
    unique_recs = 0
    for nb in sorted(norm_map):
        n_ents = norm_map[nb]
        c_ents = comp_map.get(nb)
        if c_ents is not None and c_ents == n_ents:
            pid, sidx = _append_rec(_encode_record(is_compact=False, both_domains=True, key_utf8=nb, entries=n_ents))
            domain_items.append((_FSEK_NORM_PREFIX + nb, pid, sidx))
            domain_items.append((_FSEK_COMP_PREFIX + nb, pid, sidx))
            aliased_comp.add(nb)
            shared += 1
            unique_recs += 1
        else:
            cb = nb.replace(b'-', b'')
            if cb != nb and len(norms_by_comp.get(cb, ())) == 1 and comp_map.get(cb) == n_ents:
                pid, sidx = _append_rec(_encode_record(is_compact=False, both_domains=False, comp_derivable=True, key_utf8=nb, entries=n_ents))
                domain_items.append((_FSEK_NORM_PREFIX + nb, pid, sidx))
                domain_items.append((_FSEK_COMP_PREFIX + cb, pid, sidx))
                aliased_comp.add(cb)
                shared += 1
                unique_recs += 1
            else:
                pid, sidx = _append_rec(_encode_record(is_compact=False, both_domains=False, key_utf8=nb, entries=n_ents))
                domain_items.append((_FSEK_NORM_PREFIX + nb, pid, sidx))
                unique_recs += 1
    for cb in sorted(comp_map):
        if cb in aliased_comp:
            continue
        pid, sidx = _append_rec(_encode_record(is_compact=True, both_domains=False, key_utf8=cb, entries=comp_map[cb]))
        domain_items.append((_FSEK_COMP_PREFIX + cb, pid, sidx))
        unique_recs += 1
    _flush_page()

    pages_bytes = bytes(pages_out)
    ext_bytes: bytes | None = bytes(ext_out) if ext_out else None
    pages_sha = sha256(pages_bytes).hexdigest()
    ext_sha = sha256(ext_bytes).hexdigest() if ext_bytes is not None else ''

    hk0, hk1 = derive_hash_keys(seed)
    lm_k0, lm_k1 = (hk0 ^ _FSEK_LM_SALT0) & _MASK64, (hk1 ^ _FSEK_LM_SALT1) & _MASK64
    p3_k0, p3_k1 = (hk0 ^ _FSEK_P3_SALT0) & _MASK64, (hk1 ^ _FSEK_P3_SALT1) & _MASK64
    lenmask_b, p1_b, p2_b, p3_b = _build_compact_filters(comp_map.keys(), lm_k0=lm_k0, lm_k1=lm_k1, p3_k0=p3_k0, p3_k1=p3_k1)

    num_domain_keys = len(domain_items)
    slot_bytes = 6 if num_pages <= FSEK2_MAX_PAGE_ID_6B else 8
    num_parts = max(1, int(math.ceil(num_domain_keys / FSEK2_DEFAULT_PARTITION_KEYS))) if num_domain_keys > 0 else 0
    parts: list[list[tuple[int, int, int, int, int]]] = [[] for _ in range(num_parts)]
    for dkey, pid, sidx in domain_items:
        h_part, h_bkt, h_slot, fp12 = _derive_hashes(hk0, hk1, dkey)
        parts[(h_part * num_parts) >> 64].append((h_bkt, h_slot, fp12, pid, sidx))

    part_buf = bytearray()
    pilot_buf = bytearray()
    slot_buf = bytearray()
    total_buckets = 0
    total_slots = 0
    for p_idx, p_items in enumerate(parts):
        p_seed, n_bkt, n_slt, p_pilots, placed = _build_partition_mphf(p_items, base_seed=seed, part_idx=p_idx)
        part_buf.extend(FSEK2_PART_STRUCT.pack(p_seed, total_buckets, n_bkt, total_slots, n_slt, 0))
        pilot_buf.extend(p_pilots)
        pslots = bytearray(n_slt * slot_bytes)
        for s_rel, fp12, pid, sidx in placed:
            val = ((pid + 1) << 22) | (sidx << 12) | (fp12 & FSEK2_FP12_MASK)
            pslots[s_rel * slot_bytes:(s_rel + 1) * slot_bytes] = val.to_bytes(slot_bytes, 'little')
        slot_buf.extend(pslots)
        total_buckets += n_bkt
        total_slots += n_slt

    num_keys = sum(len(v) for v in norm_map.values())
    header = {
        'schemaVersion': FSEK_V2_SCHEMA_VERSION,
        'numDocs': num_docs,
        'numKeys': num_keys,
        'numNormKeys': len(norm_map),
        'numCompactKeys': len(comp_map),
        'numDomainKeys': num_domain_keys,
        'numUniqueRecords': unique_recs,
        'sharedNormCompRecords': shared,
        'maxQueryTokens': max_query_tokens,
        'maxCompactLen': max_compact_len,
        'pageBytes': FSEK2_PAGE_BYTES,
        'numPages': num_pages,
        'pagesBytes': len(pages_bytes),
        'pagesFile': pages_filename,
        'pagesSha256': pages_sha,
        'extBytes': len(ext_bytes) if ext_bytes is not None else 0,
        'extFile': ext_filename if ext_bytes is not None else None,
        'extSha256': ext_sha,
        'numPartitions': num_parts,
        'numBuckets': total_buckets,
        'numSlots': total_slots,
        'slotBytes': slot_bytes,
        'fpBits': 12,
        'hashSeed': f'0x{seed:016x}',
        'scopeTable': [],
    }
    meta_bytes = _serialize_sectioned(FSEK_V2_MAGIC, header, {
        'partitions_bin': bytes(part_buf),
        'pilots_u8': bytes(pilot_buf),
        'slots_bin': bytes(slot_buf),
        'first_tok_lenmask_u16': lenmask_b,
        'compact_p1_bitset': p1_b,
        'compact_p2_bitset': p2_b,
        'compact_p3_bitset': p3_b,
    })
    return meta_bytes, pages_bytes, ext_bytes, len(entries)

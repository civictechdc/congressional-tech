"""Apple Silicon MLX student training, Owner Decision A4 baselines, and batched inference (`ct-pqi5`).

Pure-Python scheduling, token truncation, and payload-normalization helpers live at module level
with zero top-level MLX or Pydantic imports so offline test suites and standalone fast-silicon
entrypoints can both import this module cleanly.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import time
from typing import Any

GENRE_TO_FAMILY_MAP: dict[str, str] = {
    "hearing_or_markup_notice": "event_logistics",
    "hearing_memo_or_witness_list": "event_logistics",
    "witness_testimony": "testimony_bio_disclosure",
    "member_statement": "testimony_bio_disclosure",
    "witness_biography": "testimony_bio_disclosure",
    "truth_in_testimony": "testimony_bio_disclosure",
    "hearing_transcript": "transcript_vote_attendance",
    "committee_vote_or_action": "transcript_vote_attendance",
    "qfr_correspondence": "correspondence_qfr_oversight",
    "oversight_or_committee_letter": "correspondence_qfr_oversight",
    "external_submission_or_comment": "correspondence_qfr_oversight",
    "bill_or_amendment": "legislation_report_fiscal",
    "committee_or_agency_report": "legislation_report_fiscal",
    "budget_or_cost_estimate": "legislation_report_fiscal",
}

PRIMARY_GENRES_14: tuple[str, ...] = tuple(GENRE_TO_FAMILY_MAP.keys())

NON_USABLE_STATUSES: tuple[str, ...] = (
    "cover_or_toc",
    "govinfo_wrapper",
    "index_or_listing",
    "catalog_xml",
    "stub_or_blank",
    "error_or_block",
    "ocr_unreadable",
)

ISO_DATE_JSON_SCHEMA_PATTERN: str = "^[0-9]{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?$"

R2_HYBRID_TARGET_STEM_SUFFIXES: tuple[str, ...] = (
    ".linear_attn.in_proj_qkv",
    ".linear_attn.in_proj_z",
    ".linear_attn.out_proj",
    ".self_attn.q_proj",
    ".self_attn.k_proj",
    ".self_attn.v_proj",
    ".self_attn.o_proj",
    ".mlp.gate_proj",
    ".mlp.up_proj",
    ".mlp.down_proj",
)


def _label_bucket(ex: Mapping[str, Any]) -> str:
    if ex.get("status") == "usable" and ex.get("primary_genre"):
        return str(ex["primary_genre"])
    return f"status:{ex.get('status') or 'missing'}"


def _extract_target_payload(ex: Mapping[str, Any]) -> Mapping[str, Any]:
    raw_tgt = ex.get("target_json")
    if isinstance(raw_tgt, Mapping):
        return raw_tgt
    if isinstance(raw_tgt, str) and raw_tgt.strip():
        try:
            parsed = json.loads(raw_tgt)
            if isinstance(parsed, Mapping):
                return parsed
        except Exception:
            pass
    return ex


def _is_single_genre_qfr_packet(ex: Mapping[str, Any]) -> bool:
    if ex.get("task") != "stage1_core":
        return False
    tgt = _extract_target_payload(ex)
    pg = tgt.get("primary_genre") or ex.get("primary_genre")
    is_pkt = bool(tgt.get("is_packet", ex.get("is_packet", False)))
    cg_raw = tgt["contains_genres"] if "contains_genres" in tgt else ex.get("contains_genres")
    cg = [str(g) for g in (cg_raw or ()) if g]
    return pg == "qfr_correspondence" and is_pkt and len(set(cg)) <= 1


def _classify_round3_boundary_tags(ex: Mapping[str, Any]) -> list[str]:
    """Identify Round-3 boundary calibration cohorts strictly from `user_prompt` + train target."""
    if ex.get("task") != "stage1_core":
        return []
    tgt = _extract_target_payload(ex)
    pg = tgt.get("primary_genre") or ex.get("primary_genre")
    mf = tgt.get("media_format") or ex.get("media_format")
    is_pkt = bool(tgt.get("is_packet", ex.get("is_packet", False)))
    cg_raw = tgt["contains_genres"] if "contains_genres" in tgt else ex.get("contains_genres")
    cg = [str(g) for g in (cg_raw or ()) if g]
    prompt_l = str(ex.get("user_prompt") or "").lower()

    tags: list[str] = []
    if mf == "web_page":
        tags.append("web_page_format")
    if pg == "witness_biography" and any(
        phrase in prompt_l
        for phrase in (
            "questionnaire for judicial",
            "questionnaire for non-judicial",
            "questionnaire for presidential nominees",
        )
    ):
        tags.append("sjq_nominee_questionnaire")
    if is_pkt and len(set(cg)) >= 2:
        tags.append("multi_genre_packet")
    if pg == "qfr_correspondence" and not is_pkt:
        tags.append("qfr_single_doc")
    if pg == "external_submission_or_comment" and "for the record" in prompt_l:
        tags.append("for_the_record_external")
    if pg == "hearing_transcript" and "business meeting" in prompt_l:
        tags.append("business_meeting_transcript")
    return tags


def build_genre_balanced_sft_schedule(
    examples: Sequence[Mapping[str, Any]],
    *,
    seed: int = 20261127,
    target_per_genre: int = 220,
    max_per_genre: int = 280,
    non_usable_target_each: int = 24,
    include_specialist_ratio: float = 0.0,
    bucket_target_overrides: Mapping[str, int] | None = None,
    boundary_upsample_targets: Mapping[str, int] | None = None,
    exclude_single_genre_qfr_packets: bool = False,
    interleave_buckets: bool = False,
) -> list[dict[str, Any]]:
    """Create a class-balanced training schedule over `stage1_core` (+ optional boundary & Stage-2 slices)."""
    rng = random.Random(seed)
    stage1_by_bucket: dict[str, list[dict[str, Any]]] = {}
    stage1_filtered: list[dict[str, Any]] = []
    stage2_examples: list[dict[str, Any]] = []

    for ex in examples:
        d = dict(ex)
        task = str(d.get("task") or "")
        if task == "stage1_core":
            if exclude_single_genre_qfr_packets and _is_single_genre_qfr_packet(d):
                continue
            stage1_filtered.append(d)
            stage1_by_bucket.setdefault(_label_bucket(d), []).append(d)
        elif task.startswith("stage2:"):
            stage2_examples.append(d)

    scheduled: list[dict[str, Any]] = []
    for bucket in sorted(stage1_by_bucket):
        pool = list(stage1_by_bucket[bucket])
        rng.shuffle(pool)
        if bucket_target_overrides and bucket in bucket_target_overrides:
            tgt = int(bucket_target_overrides[bucket])
        elif bucket.startswith("status:"):
            tgt = max(len(pool), non_usable_target_each)
        else:
            if len(pool) >= max_per_genre:
                tgt = max_per_genre
            elif len(pool) < target_per_genre:
                tgt = target_per_genre
            else:
                tgt = len(pool)

        if len(pool) >= tgt:
            scheduled.extend(pool[:tgt])
        else:
            reps = tgt // len(pool)
            rem = tgt % len(pool)
            for _ in range(reps):
                scheduled.extend(pool)
            if rem:
                scheduled.extend(pool[:rem])

    if boundary_upsample_targets:
        by_tag: dict[str, list[dict[str, Any]]] = {}
        for d in stage1_filtered:
            for tag in _classify_round3_boundary_tags(d):
                by_tag.setdefault(tag, []).append(d)
        for tag in sorted(boundary_upsample_targets):
            target_cnt = int(boundary_upsample_targets[tag])
            pool = list(by_tag.get(tag, ()))
            if not pool or target_cnt <= 0:
                continue
            existing = sum(1 for item in scheduled if tag in _classify_round3_boundary_tags(item))
            need = target_cnt - existing
            if need <= 0:
                continue
            added = 0
            while added < need:
                cycle = list(pool)
                rng.shuffle(cycle)
                take = min(len(cycle), need - added)
                scheduled.extend(dict(x) for x in cycle[:take])
                added += take

    if include_specialist_ratio > 0.0 and stage2_examples:
        n_s2 = max(1, int(round(len(scheduled) * include_specialist_ratio)))
        s2_pool = list(stage2_examples)
        rng.shuffle(s2_pool)
        while len(s2_pool) < n_s2:
            extra = list(stage2_examples)
            rng.shuffle(extra)
            s2_pool.extend(extra)
        scheduled.extend(s2_pool[:n_s2])

    if interleave_buckets and scheduled:
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in scheduled:
            gkey = (str(item.get("task") or ""), _label_bucket(item))
            groups.setdefault(gkey, []).append(item)
        for items in groups.values():
            rng.shuffle(items)
        interleaved: list[dict[str, Any]] = []
        active = sorted(groups.keys())
        pos = {k: 0 for k in active}
        while active:
            round_keys = list(active)
            rng.shuffle(round_keys)
            next_active: list[tuple[str, str]] = []
            for k in round_keys:
                idx = pos[k]
                lst = groups[k]
                interleaved.append(lst[idx])
                if idx + 1 < len(lst):
                    pos[k] = idx + 1
                    next_active.append(k)
            active = sorted(next_active)
        return interleaved

    rng.shuffle(scheduled)
    return scheduled


def stratified_dev_sample(
    examples: Sequence[Mapping[str, Any]],
    *,
    per_genre: int = 4,
    max_non_usable: int = 4,
    seed: int = 20261127,
) -> list[dict[str, Any]]:
    """Deterministically sample `per_genre` Stage-1 examples per genre plus `max_non_usable` stubs."""
    rng = random.Random(seed)
    by_genre: dict[str, list[dict[str, Any]]] = {}
    non_usable: list[dict[str, Any]] = []
    for ex in examples:
        if ex.get("task") != "stage1_core":
            continue
        d = dict(ex)
        if d.get("status") == "usable" and d.get("primary_genre"):
            by_genre.setdefault(str(d["primary_genre"]), []).append(d)
        else:
            non_usable.append(d)

    out: list[dict[str, Any]] = []
    for genre in PRIMARY_GENRES_14:
        pool = list(by_genre.get(genre, ()))
        rng.shuffle(pool)
        out.extend(pool[:per_genre])
    if max_non_usable > 0 and non_usable:
        rng.shuffle(non_usable)
        out.extend(non_usable[:max_non_usable])
    return out


def truncate_prompt_keeping_head_tail(
    prompt_ids: Sequence[int],
    max_prompt_tokens: int,
    *,
    head_ratio: float = 0.72,
) -> list[int]:
    """Bound prompt token length while preserving system instructions and head+tail window signals."""
    ids = list(prompt_ids)
    if max_prompt_tokens <= 0 or len(ids) <= max_prompt_tokens:
        return ids
    if max_prompt_tokens == 1:
        return ids[:1]
    head_len = max(1, min(max_prompt_tokens - 1, int(round(max_prompt_tokens * head_ratio))))
    tail_len = max_prompt_tokens - head_len
    return ids[:head_len] + ids[-tail_len:]


def _extract_doc_text_from_prompt(user_prompt: str) -> str:
    start_marker = "<<<DOC_TEXT>>>\n"
    end_marker = "\n<<<END_DOC_TEXT>>>"
    s = user_prompt.find(start_marker)
    if s < 0:
        return user_prompt
    s += len(start_marker)
    e = user_prompt.rfind(end_marker)
    return user_prompt[s:e] if e >= s else user_prompt[s:]


_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_PUNCT_SPACING_CHARS = frozenset(",./-:;")


def _has_alnum_boundaries(text: str, start: int, end: int, quote: str) -> bool:
    if not quote:
        return False
    if _ASCII_ALNUM_RE.fullmatch(quote[0]) and start > 0 and _ASCII_ALNUM_RE.fullmatch(text[start - 1]):
        return False
    if _ASCII_ALNUM_RE.fullmatch(quote[-1]) and end < len(text) and _ASCII_ALNUM_RE.fullmatch(text[end]):
        return False
    return True


def _find_grounded_slice(doc_text: str, quote: str) -> tuple[str, int, int] | None:
    """Locate `quote` in `doc_text` via exact, collapsed-ws, or punctuation-spacing normalization."""
    if not doc_text or not quote or not quote.strip():
        return None

    # 1. Exact substring match (and .strip()), enforcing alphanumeric edge boundaries.
    for cand in (quote, quote.strip()):
        if not cand:
            continue
        pos = 0
        while True:
            idx = doc_text.find(cand, pos)
            if idx < 0:
                break
            end = idx + len(cand)
            if _has_alnum_boundaries(doc_text, idx, end, cand):
                return doc_text[idx:end], idx, end
            pos = idx + 1

    stripped = quote.strip()
    lead_bnd = r"(?<![A-Za-z0-9])" if _ASCII_ALNUM_RE.fullmatch(stripped[0]) else ""
    trail_bnd = r"(?![A-Za-z0-9])" if _ASCII_ALNUM_RE.fullmatch(stripped[-1]) else ""

    # 2. Collapsed-whitespace match with alphanumeric edge boundaries.
    ws_tokens = [tok for tok in stripped.split() if tok]
    if ws_tokens:
        pat = lead_bnd + r"\s+".join(re.escape(t) for t in ws_tokens) + trail_bnd
        m = re.search(pat, doc_text)
        if m is not None:
            return doc_text[m.start() : m.end()], m.start(), m.end()

    # 3. Punctuation-spacing normalization: allow `\s*` ONLY immediately before/after `,./-:;`.
    punct_tokens = re.findall(r"[,./\-:;]|[^\s,./\-:;]+", stripped)
    if len(punct_tokens) >= 2 and any(tok in _PUNCT_SPACING_CHARS for tok in punct_tokens):
        parts: list[str] = []
        for idx, tok in enumerate(punct_tokens):
            if idx > 0:
                prev_tok = punct_tokens[idx - 1]
                sep = r"\s*" if (tok in _PUNCT_SPACING_CHARS or prev_tok in _PUNCT_SPACING_CHARS) else r"\s+"
                parts.append(sep)
            parts.append(re.escape(tok))
        pat = lead_bnd + "".join(parts) + trail_bnd
        m = re.search(pat, doc_text)
        if m is not None:
            return doc_text[m.start() : m.end()], m.start(), m.end()
    return None


def sanitize_decoded_core_grounding(
    core_obj: Mapping[str, Any] | None,
    doc_text: str,
    *,
    return_audit: bool = False,
) -> dict[str, Any] | tuple[dict[str, Any], list[str]]:
    """Enforce verbatim `<<<DOC_TEXT>>>` span grounding and optionally return failed raw fields."""
    out = normalize_predicted_core_payload(core_obj)
    raw_ungrounded_fields: list[str] = []
    if not out or not doc_text:
        return (out, raw_ungrounded_fields) if return_audit else out

    # 1. Title span + verbatim_title must ground directly in <<<DOC_TEXT>>> (never Context title leaks).
    t_span = out.get("title_span")
    v_title = out.get("verbatim_title")
    if t_span is not None:
        raw_t_quote = str(t_span.get("quote")) if isinstance(t_span, Mapping) and isinstance(t_span.get("quote"), str) else ""
        hit = _find_grounded_slice(doc_text, raw_t_quote) if raw_t_quote else None
        if hit is not None:
            q, s, e = hit
            out["title_span"] = {"quote": q, "start": s, "end": e}
            out["verbatim_title"] = " ".join(q.split())
        else:
            raw_ungrounded_fields.append("title_span")
            if isinstance(v_title, str) and v_title.strip() and _find_grounded_slice(doc_text, v_title) is None:
                raw_ungrounded_fields.append("verbatim_title")
            out["title_span"] = None
            out["verbatim_title"] = None
    elif isinstance(v_title, str) and v_title.strip():
        hit = _find_grounded_slice(doc_text, v_title)
        if hit is not None:
            q, s, e = hit
            out["title_span"] = {"quote": q, "start": s, "end": e}
            out["verbatim_title"] = " ".join(q.split())
        else:
            raw_ungrounded_fields.append("verbatim_title")
            out["verbatim_title"] = None

    # 2. Keep only date_spans grounded in <<<DOC_TEXT>>>; clear doc_date if none remain.
    clean_dates: list[dict[str, Any]] = []
    for idx, ds in enumerate(out.get("date_spans") or []):
        raw_d_quote = str(ds.get("quote")) if isinstance(ds, Mapping) and isinstance(ds.get("quote"), str) else ""
        hit = _find_grounded_slice(doc_text, raw_d_quote) if raw_d_quote else None
        if hit is not None:
            q, s, e = hit
            clean_dates.append({"quote": q, "start": s, "end": e})
        else:
            raw_ungrounded_fields.append(f"date_spans[{idx}]")
    out["date_spans"] = clean_dates
    if not clean_dates:
        out["doc_date"] = None
    return (out, raw_ungrounded_fields) if return_audit else out


def _update_string_schema_branch(prop_node: dict[str, Any], updates: Mapping[str, Any]) -> None:
    """Apply JSON Schema string constraints onto `anyOf`'s string branch or a direct string node."""
    any_of = prop_node.get("anyOf")
    if isinstance(any_of, list):
        for key in updates:
            prop_node.pop(key, None)
        for branch in any_of:
            if isinstance(branch, dict) and branch.get("type") == "string":
                branch.update(updates)
        return
    if prop_node.get("type") == "string":
        prop_node.update(updates)


def _tighten_schema_node(node: Any, *, max_span_quote_chars: int) -> None:
    """Recursively enforce `additionalProperties: False` on objects and cap any inlined SpanRef quotes."""
    if not isinstance(node, dict):
        return
    props = node.get("properties")
    if node.get("type") == "object" or isinstance(props, dict):
        if "additionalProperties" not in node:
            node["additionalProperties"] = False
        if isinstance(props, dict):
            if "quote" in props and ("start" in props or "end" in props):
                quote_node = props.get("quote")
                if isinstance(quote_node, dict):
                    _update_string_schema_branch(quote_node, {"maxLength": int(max_span_quote_chars)})
            for child in props.values():
                _tighten_schema_node(child, max_span_quote_chars=max_span_quote_chars)
    items = node.get("items")
    if isinstance(items, dict):
        _tighten_schema_node(items, max_span_quote_chars=max_span_quote_chars)
    elif isinstance(items, list):
        for item_node in items:
            _tighten_schema_node(item_node, max_span_quote_chars=max_span_quote_chars)
    for branch_key in ("anyOf", "oneOf", "allOf"):
        branches = node.get(branch_key)
        if isinstance(branches, list):
            for branch in branches:
                _tighten_schema_node(branch, max_span_quote_chars=max_span_quote_chars)
    for defs_key in ("$defs", "definitions"):
        defs_map = node.get(defs_key)
        if isinstance(defs_map, dict):
            for def_node in defs_map.values():
                _tighten_schema_node(def_node, max_span_quote_chars=max_span_quote_chars)


def bounded_core_decoding_schema(
    core_schema: Mapping[str, Any],
    *,
    max_topics: int = 6,
    max_date_spans: int = 6,
    max_committees: int = 8,
    max_subcommittees: int = 6,
    max_contains_genres: int = 6,
    max_rationale_chars: int = 280,
    max_title_chars: int = 320,
    max_span_quote_chars: int = 320,
    max_gist_chars: int = 220,
    max_subkind_chars: int = 96,
    max_topic_chars: int = 96,
    max_committee_chars: int = 160,
) -> dict[str, Any]:
    """Copy `CoreEnvelopeExtraction` schema with hardened array, string, and date pattern constraints."""
    sch = json.loads(json.dumps(dict(core_schema)))
    props = sch.get("properties")
    if isinstance(props, dict):
        array_caps = {
            "topics": int(max_topics),
            "date_spans": int(max_date_spans),
            "committees": int(max_committees),
            "subcommittees": int(max_subcommittees),
            "contains_genres": int(max_contains_genres),
        }
        array_item_caps = {
            "topics": int(max_topic_chars),
            "committees": int(max_committee_chars),
            "subcommittees": int(max_committee_chars),
        }
        for field_name, cap in array_caps.items():
            node = props.get(field_name)
            if isinstance(node, dict):
                node["maxItems"] = cap
                item_cap = array_item_caps.get(field_name)
                if item_cap is not None and isinstance(node.get("items"), dict):
                    _update_string_schema_branch(node["items"], {"maxLength": item_cap})
        if isinstance(props.get("rationale"), dict):
            _update_string_schema_branch(props["rationale"], {"maxLength": int(max_rationale_chars)})
        if isinstance(props.get("doc_date"), dict):
            _update_string_schema_branch(props["doc_date"], {"pattern": ISO_DATE_JSON_SCHEMA_PATTERN})
        if isinstance(props.get("verbatim_title"), dict):
            _update_string_schema_branch(props["verbatim_title"], {"maxLength": int(max_title_chars)})
        if isinstance(props.get("gist"), dict):
            _update_string_schema_branch(props["gist"], {"maxLength": int(max_gist_chars)})
        if isinstance(props.get("subkind"), dict):
            _update_string_schema_branch(props["subkind"], {"maxLength": int(max_subkind_chars)})
    _tighten_schema_node(sch, max_span_quote_chars=max_span_quote_chars)
    return sch


def normalize_predicted_core_payload(raw_obj: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize schema-decoded CoreEnvelope dict cleanly without requiring Pydantic."""
    if not isinstance(raw_obj, Mapping):
        return {}
    out = dict(raw_obj)
    status = out.get("status")
    rationale = out.get("rationale")
    if isinstance(rationale, str) and len(rationale) > 280:
        out["rationale"] = rationale[:277].rstrip() + "..."
    gist = out.get("gist")
    if isinstance(gist, str) and len(gist) > 220:
        out["gist"] = gist[:217].rstrip() + "..."
    if status != "usable":
        out["media_format"] = None
        out["is_packet"] = False
        out["contains_genres"] = []
        out["primary_genre"] = None
        out["specialist_family"] = None
    else:
        genre = out.get("primary_genre")
        if isinstance(genre, str) and genre in GENRE_TO_FAMILY_MAP:
            out["specialist_family"] = GENRE_TO_FAMILY_MAP[genre]
        cg = out.get("contains_genres")
        if not out.get("is_packet") or not isinstance(cg, list):
            out["contains_genres"] = []
    for list_key in ("date_spans", "committees", "subcommittees", "topics"):
        if list_key not in out or not isinstance(out[list_key], list):
            out[list_key] = []
    if len(out["topics"]) > 8:
        seen_t: list[str] = []
        for t in out["topics"]:
            if isinstance(t, str) and t not in seen_t:
                seen_t.append(t)
            if len(seen_t) >= 8:
                break
        out["topics"] = seen_t
    return out


def select_r2_lora_stems(
    stem_dims: Mapping[str, tuple[int, int]],
    *,
    lora_start_layer: int = 8,
    num_layers: int = 32,
) -> dict[str, tuple[int, int]]:
    """Select Hybrid-GDN `R2` LoRA stems (freezing `in_proj_a`/`in_proj_b`/`conv1d`/`A_log`/`dt_bias`)."""
    selected: dict[str, tuple[int, int]] = {}
    eff_start = max(0, min(lora_start_layer, num_layers - 1))
    for stem, dims in stem_dims.items():
        parts = stem.split(".")
        if len(parts) >= 3 and parts[0] == "model" and parts[1] == "layers" and parts[2].isdigit():
            layer_idx = int(parts[2])
            if layer_idx < eff_start:
                continue
        if any(stem.endswith(suf) for suf in R2_HYBRID_TARGET_STEM_SUFFIXES):
            selected[stem] = dims
    return selected


def check_local_gpu_preflight(
    check_path: str | Path = "/",
    *,
    min_free_gib: float = 35.0,
) -> dict[str, Any]:
    """Verify disk headroom (>= 35 GiB) and no competing local MLX/GPU job before Metal runs."""
    usage = shutil.disk_usage(str(check_path))
    free_gib = usage.free / float(1 << 30)
    ps_out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,stat=,command="], text=True)
    ancestors: set[int] = {os.getpid()}
    ppid_map: dict[int, int] = {}
    parsed_rows: list[tuple[int, int, str, str]] = []
    for line in ps_out.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        pid_i, ppid_i, _stat_s, cmd = int(parts[0]), int(parts[1]), parts[2], parts[3]
        ppid_map[pid_i] = ppid_i
        parsed_rows.append((pid_i, ppid_i, cmd, line.strip()))
    cur = os.getpid()
    while cur in ppid_map and ppid_map[cur] not in ancestors and ppid_map[cur] > 0:
        ancestors.add(ppid_map[cur])
        cur = ppid_map[cur]

    gpu_patterns = ("fast_qwen3", "fast_gemma4", "fast_decision_models", "run_docmeta_v7_student", "mlx.core")
    competing: list[str] = []
    for pid_i, _ppid_i, cmd, raw_line in parsed_rows:
        if pid_i in ancestors:
            continue
        low = cmd.lower()
        if "python" in low and any(pat.lower() in low for pat in gpu_patterns):
            if "pytest" in low and "_cpu.py" in low and "not _gpu" in low:
                continue
            competing.append(raw_line)

    errors: list[str] = []
    if free_gib < min_free_gib:
        errors.append(f"free_disk_gib={free_gib:.2f} < {min_free_gib:.2f}")
    if competing:
        errors.append(f"competing_mlx_gpu_processes={len(competing)}: {competing[:3]}")
    return {
        "ok": len(errors) == 0,
        "free_disk_gib": round(free_gib, 2),
        "competing_processes": competing,
        "errors": errors,
    }


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _macro_f1_simple(y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str]) -> float:
    f1s: list[float] = []
    for lbl in labels:
        tp = sum(1 for yt, yp in zip(y_true, y_pred) if yt == lbl and yp == lbl)
        fp = sum(1 for yt, yp in zip(y_true, y_pred) if yt != lbl and yp == lbl)
        fn = sum(1 for yt, yp in zip(y_true, y_pred) if yt == lbl and yp != lbl)
        denom = (2 * tp) + fp + fn
        f1s.append((2.0 * tp / denom) if denom > 0 else 0.0)
    return sum(f1s) / len(f1s) if f1s else 0.0


def _gwet_ac1_simple(y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str]) -> float:
    n = len(y_true)
    if n == 0 or len(labels) < 2:
        return 0.0
    pa = sum(1 for yt, yp in zip(y_true, y_pred) if yt == yp) / n
    q = len(labels)
    c_true = Counter(y_true)
    c_pred = Counter(y_pred)
    pe_num = 0.0
    for lbl in labels:
        pi_k = (c_true[lbl] + c_pred[lbl]) / (2.0 * n)
        pe_num += pi_k * (1.0 - pi_k)
    pe = pe_num / (q - 1)
    if pe >= 1.0 - 1e-12:
        return 1.0 if pa >= 1.0 - 1e-12 else 0.0
    return (pa - pe) / (1.0 - pe)


def run_tfidf_512_encoder_probe(
    train_examples: Sequence[Mapping[str, Any]],
    dev_examples: Sequence[Mapping[str, Any]],
    *,
    max_chars_512_tok: int = 2200,
) -> dict[str, Any]:
    """Measure a fast 512-token truncated linear probe simulating Tier-1 encoder capacity limits."""
    import numpy as np

    t0 = time.perf_counter()
    usable_train = [e for e in train_examples if e.get("task") == "stage1_core" and e.get("status") == "usable" and e.get("primary_genre")]
    usable_dev = [e for e in dev_examples if e.get("task") == "stage1_core" and e.get("status") == "usable" and e.get("primary_genre")]

    def _tokens(txt: str) -> list[str]:
        head = txt[:max_chars_512_tok].lower()
        return [w for w in head.replace("\n", " ").split() if len(w) >= 3]

    df_counts: Counter[str] = Counter()
    doc_toks: list[Counter[str]] = []
    for e in usable_train:
        toks = Counter(_tokens(str(e.get("user_prompt") or "")))
        doc_toks.append(toks)
        for t in toks:
            df_counts[t] += 1

    vocab = [t for t, c in df_counts.most_common(4096) if c >= 3]
    v_idx = {t: i for i, t in enumerate(vocab)}
    n_docs = len(usable_train)
    idf = np.array([math.log((1.0 + n_docs) / (1.0 + df_counts[t])) + 1.0 for t in vocab], dtype=np.float32)

    def _encode_mat(items: Sequence[Mapping[str, Any]]) -> np.ndarray:
        mat = np.zeros((len(items), len(vocab)), dtype=np.float32)
        for row_i, e in enumerate(items):
            cnt = Counter(_tokens(str(e.get("user_prompt") or "")))
            for tok, tf in cnt.items():
                j = v_idx.get(tok)
                if j is not None:
                    mat[row_i, j] = (1.0 + math.log(tf)) * idf[j]
            norm = float(np.linalg.norm(mat[row_i]))
            if norm > 1e-8:
                mat[row_i] /= norm
        return mat

    x_tr = _encode_mat(usable_train)
    y_tr = np.zeros((len(usable_train), len(PRIMARY_GENRES_14)), dtype=np.float32)
    g2i = {g: i for i, g in enumerate(PRIMARY_GENRES_14)}
    class_counts = Counter(str(e["primary_genre"]) for e in usable_train)
    weights = np.zeros(len(usable_train), dtype=np.float32)
    for row_i, e in enumerate(usable_train):
        g = str(e["primary_genre"])
        y_tr[row_i, g2i[g]] = 1.0
        weights[row_i] = math.sqrt(len(usable_train) / (len(PRIMARY_GENRES_14) * max(1, class_counts[g])))

    xw = x_tr * weights[:, None]
    yw = y_tr * weights[:, None]
    gram = xw.T @ xw + 2.0 * np.eye(len(vocab), dtype=np.float32)
    w_mat = np.linalg.solve(gram, xw.T @ yw)

    x_dev = _encode_mat(usable_dev)
    logits = x_dev @ w_mat
    preds = [PRIMARY_GENRES_14[int(idx)] for idx in np.argmax(logits, axis=1)]
    trues = [str(e["primary_genre"]) for e in usable_dev]
    elapsed = time.perf_counter() - t0
    return {
        "model": "tier1_tfidf_ridge_512tok_cap",
        "eval_docs": len(usable_dev),
        "usable_macro_f1": round(_macro_f1_simple(trues, preds, PRIMARY_GENRES_14), 4),
        "usable_gwet_ac1": round(_gwet_ac1_simple(trues, preds, PRIMARY_GENRES_14), 4),
        "json_schema_capable": False,
        "span_ref_capable": False,
        "wall_sec": round(elapsed, 3),
        "note": "Simulates 512-token encoder truncation (`max_chars=2200`); cannot emit SpanRef, verbatim_title, date_spans, or specialist JSON.",
    }


def _save_peft_lora_adapter(
    out_dir: Path,
    lora_params: Mapping[str, tuple[Any, Any]],
    *,
    rank: int,
    lora_alpha: float,
    meta: Mapping[str, Any],
) -> Path:
    import mlx.core as mx

    out_dir.mkdir(parents=True, exist_ok=True)
    tensors: dict[str, Any] = {}
    for stem, (la, lb) in lora_params.items():
        tensors[f"{stem}.lora_A.weight"] = la.astype(mx.bfloat16)
        tensors[f"{stem}.lora_B.weight"] = lb.astype(mx.bfloat16)
    mx.save_safetensors(str(out_dir / "adapters.safetensors"), tensors)
    (out_dir / "adapter_config.json").write_text(
        json.dumps(
            {
                "peft_type": "LORA",
                "r": int(rank),
                "lora_alpha": float(lora_alpha),
                "target_modules": list(R2_HYBRID_TARGET_STEM_SUFFIXES),
                "bias": "none",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (out_dir / "train_meta.json").write_text(json.dumps(dict(meta), indent=2) + "\n", encoding="utf-8")
    return out_dir


def run_qwen3_inference_batch(
    examples: Sequence[Mapping[str, Any]],
    *,
    core_schema: Mapping[str, Any],
    lora_adapter: str | Path | None = None,
    model_dir: str = "4b",
    max_tokens: int = 1024,
    batch_size: int = 8,
    chunk_size: int = 64,
    rolling: bool = False,
    kv_i8: str | None = None,
    retry_on_invalid: bool = True,
    out_jsonl: str | Path | None = None,
    check_preflight: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run batched schema-constrained `FastQwen3Engine` inference with `enable_thinking=False`."""
    eff_kv_i8 = kv_i8 if kv_i8 is not None else ("bf16" if rolling else "auto")
    out_path = Path(out_jsonl) if out_jsonl is not None else None
    done_by_key: dict[str, dict[str, Any]] = {}
    if out_path is not None and out_path.is_file():
        for prev in load_jsonl(out_path):
            done_by_key[str(prev["doc_key"])] = prev

    pending = [dict(ex) for ex in examples if str(ex["doc_key"]) not in done_by_key]
    results: list[dict[str, Any]] = list(done_by_key.values())
    if not pending:
        cached_vj = sum(1 for r in results if bool(r.get("valid_json", False)))
        cached_vs = sum(1 for r in results if bool(r.get("valid_schema", False)))
        return results, {
            "model": f"Qwen3.5-4B-OptiQ-4bit{'+LoRA' if lora_adapter else ''}",
            "total_docs": len(results),
            "newly_inferred_docs": 0,
            "rolling": bool(rolling),
            "kv_i8": eff_kv_i8,
            "retried_docs": 0,
            "retry_recovered_docs": 0,
            "valid_json_rate": round(cached_vj / float(len(results)), 4) if results else 1.0,
            "valid_schema_rate": round(cached_vs / float(len(results)), 4) if results else 1.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "wall_sec": 0.0,
            "docs_per_sec": None,
            "decode_tok_s": None,
            "peak_mem_gb": 0.0,
        }

    if check_preflight:
        pre = check_local_gpu_preflight()
        if not pre["ok"]:
            raise RuntimeError(f"GPU preflight check failed: {pre['errors']}")

    import mlx.core as mx
    from fast_qwen3 import FastQwen3Engine

    mx.reset_peak_memory()
    engine = FastQwen3Engine(
        model_dir=model_dir,
        lora_adapter=lora_adapter,
        default_enable_thinking=False,
        default_thinking_budget=0,
        kv_i8=eff_kv_i8,
        local_files_only=True,
        warmup=True,
    )

    t0 = time.perf_counter()
    total_prompt_tok = 0
    total_comp_tok = 0
    valid_json_n = 0
    valid_schema_n = 0
    retried_docs = 0
    retry_recovered_docs = 0

    dec_schema = bounded_core_decoding_schema(core_schema)
    try:
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        for start in range(0, len(pending), max(1, chunk_size)):
            chunk = pending[start : start + max(1, chunk_size)]
            prompts = [str(ex["user_prompt"]) for ex in chunk]
            sys_p = str(chunk[0]["system_prompt"])
            res = engine.generate_batch(
                prompts,
                system_prompt=sys_p,
                json_schema=dec_schema,
                max_tokens=max_tokens,
                temperature=0.0,
                enable_thinking=False,
                batch_size=batch_size,
                rolling=bool(rolling),
            )
            chunk_elapsed = float(res.stats.get("elapsed_sec") or 0.0)
            per_doc_sec = chunk_elapsed / max(1, len(chunk))
            new_rows: list[dict[str, Any]] = []
            for ex, item in zip(chunk, res.items):
                total_prompt_tok += int(item.prompt_tokens)
                total_comp_tok += int(item.completion_tokens)
                doc_elapsed = per_doc_sec
                retried_flag = False
                retry_error: str | None = None
                if retry_on_invalid and (
                    not bool(item.valid_schema) or str(item.finish_reason or "") == "length"
                ):
                    retried_docs += 1
                    retried_flag = True
                    ex_sys = str(ex["system_prompt"])
                    t_retry = time.perf_counter()
                    try:
                        retry_res = engine.generate_batch(
                            [str(ex["user_prompt"])],
                            system_prompt=ex_sys,
                            json_schema=dec_schema,
                            max_tokens=max(int(max_tokens), 1024),
                            temperature=0.15,
                            seed=42,
                            enable_thinking=False,
                            batch_size=1,
                            rolling=False,
                        )
                    except Exception as exc:
                        retry_error = f"{type(exc).__name__}: {exc}"
                        doc_elapsed += time.perf_counter() - t_retry
                    else:
                        retry_elapsed = float((getattr(retry_res, "stats", None) or {}).get("elapsed_sec") or (time.perf_counter() - t_retry))
                        doc_elapsed += retry_elapsed
                        if retry_res.items:
                            retry_item = retry_res.items[0]
                            total_prompt_tok += int(retry_item.prompt_tokens)
                            total_comp_tok += int(retry_item.completion_tokens)
                            orig_valid = bool(item.valid_schema)
                            orig_len = str(item.finish_reason or "") == "length"
                            retry_valid = bool(retry_item.valid_schema)
                            retry_len = str(retry_item.finish_reason or "") == "length"
                            improved = (
                                (not orig_valid and (retry_valid or (bool(retry_item.valid_json) and not bool(item.valid_json))))
                                or (orig_valid and orig_len and retry_valid and not retry_len)
                            )
                            recovered = retry_valid and not retry_len and (not orig_valid or orig_len)
                            if improved:
                                item = retry_item
                            if recovered:
                                retry_recovered_docs += 1

                valid_json_n += int(bool(item.valid_json))
                valid_schema_n += int(bool(item.valid_schema))
                parsed_obj = item.parsed
                if parsed_obj is None and item.text:
                    try:
                        parsed_obj = json.loads(item.text)
                    except Exception:
                        parsed_obj = None
                doc_txt = _extract_doc_text_from_prompt(str(ex["user_prompt"]))
                norm_core, raw_ungrounded = sanitize_decoded_core_grounding(
                    parsed_obj, doc_txt, return_audit=True
                )
                rec = {
                    "doc_key": str(ex["doc_key"]),
                    "split": ex.get("split"),
                    "core": norm_core,
                    "specialist": None,
                    "raw_ungrounded_fields": raw_ungrounded,
                    "raw_text": item.text,
                    "valid_json": bool(item.valid_json),
                    "valid_schema": bool(item.valid_schema),
                    "finish_reason": item.finish_reason,
                    "prompt_tokens": int(item.prompt_tokens),
                    "completion_tokens": int(item.completion_tokens),
                    "elapsed_sec": round(doc_elapsed, 4),
                }
                if retried_flag:
                    rec["retried"] = True
                if retry_error is not None:
                    rec["retry_error"] = retry_error
                new_rows.append(rec)
                results.append(rec)
            if out_path is not None and new_rows:
                with out_path.open("a", encoding="utf-8") as fh:
                    for rec in new_rows:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            mx.clear_cache()
    finally:
        peak_gb = mx.get_peak_memory() / float(1 << 30)
        close_fn = getattr(engine, "close", None)
        if callable(close_fn):
            close_fn()

    wall = time.perf_counter() - t0
    all_valid_json = sum(1 for r in results if bool(r.get("valid_json", False)))
    all_valid_schema = sum(1 for r in results if bool(r.get("valid_schema", False)))
    stats = {
        "model": f"Qwen3.5-4B-OptiQ-4bit{'+LoRA' if lora_adapter else ''}",
        "total_docs": len(results),
        "newly_inferred_docs": len(pending),
        "rolling": bool(rolling),
        "kv_i8": eff_kv_i8,
        "retried_docs": retried_docs,
        "retry_recovered_docs": retry_recovered_docs,
        "valid_json_rate": round(all_valid_json / float(len(results)), 4) if results else 1.0,
        "valid_schema_rate": round(all_valid_schema / float(len(results)), 4) if results else 1.0,
        "newly_inferred_valid_json_rate": round(valid_json_n / float(len(pending)), 4),
        "newly_inferred_valid_schema_rate": round(valid_schema_n / float(len(pending)), 4),
        "prompt_tokens": total_prompt_tok,
        "completion_tokens": total_comp_tok,
        "wall_sec": round(wall, 3),
        "docs_per_sec": round(len(pending) / wall, 3) if wall > 0 else None,
        "decode_tok_s": round(total_comp_tok / wall, 2) if wall > 0 and total_comp_tok > 0 else None,
        "peak_mem_gb": round(peak_gb, 3),
    }
    return results, stats


def run_gemma4_baseline_batch(
    examples: Sequence[Mapping[str, Any]],
    *,
    core_schema: Mapping[str, Any],
    repo_id: str = "mlx-community/gemma-4-E2B-it-qat-4bit",
    max_tokens: int = 512,
    batch_size: int = 4,
    out_jsonl: str | Path | None = None,
    check_preflight: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run schema-constrained `FastGemma4Engine` baseline logging `<|channel>` stripping telemetry."""
    if check_preflight:
        pre = check_local_gpu_preflight()
        if not pre["ok"]:
            raise RuntimeError(f"GPU preflight check failed: {pre['errors']}")

    import mlx.core as mx
    from fast_gemma4 import FastGemma4Engine

    mx.reset_peak_memory()
    engine = FastGemma4Engine(
        model_dir=repo_id,
        default_mode="gpu",
        kv_i8="auto",
        local_files_only=True,
        warmup=True,
    )
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    channel_stripped_count = 0
    valid_json_n = 0
    valid_schema_n = 0
    total_comp_tok = 0

    try:
        for start in range(0, len(examples), max(1, batch_size)):
            chunk = list(examples[start : start + max(1, batch_size)])
            prompts = [str(ex["user_prompt"]) for ex in chunk]
            sys_p = str(chunk[0]["system_prompt"])
            res = engine.generate_batch(
                prompts,
                system_prompt=sys_p,
                json_schema=dict(core_schema),
                max_tokens=max_tokens,
                temperature=0.0,
                enable_thinking=False,
                batch_size=batch_size,
            )
            per_doc = float(res.stats.get("elapsed_sec") or 0.0) / max(1, len(chunk))
            for ex, item in zip(chunk, res.items):
                total_comp_tok += int(item.completion_tokens)
                valid_json_n += int(bool(item.valid_json))
                valid_schema_n += int(bool(item.valid_schema))
                if item.reasoning:
                    channel_stripped_count += 1
                parsed_obj = item.parsed
                if parsed_obj is None and item.text:
                    try:
                        parsed_obj = json.loads(item.text)
                    except Exception:
                        parsed_obj = None
                results.append(
                    {
                        "doc_key": str(ex["doc_key"]),
                        "split": ex.get("split"),
                        "core": normalize_predicted_core_payload(parsed_obj),
                        "specialist": None,
                        "raw_text": item.text,
                        "stripped_channel_reasoning": item.reasoning,
                        "valid_json": bool(item.valid_json),
                        "valid_schema": bool(item.valid_schema),
                        "finish_reason": item.finish_reason,
                        "prompt_tokens": int(item.prompt_tokens),
                        "completion_tokens": int(item.completion_tokens),
                        "elapsed_sec": round(per_doc, 4),
                    }
                )
            mx.clear_cache()
    finally:
        peak_gb = mx.get_peak_memory() / float(1 << 30)
        close_fn = getattr(engine, "close", None)
        if callable(close_fn):
            close_fn()

    wall = time.perf_counter() - t0
    if out_jsonl is not None:
        p = Path(out_jsonl)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as fh:
            for rec in results:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    stats = {
        "model": repo_id,
        "total_docs": len(results),
        "channel_token_stripped_docs": channel_stripped_count,
        "valid_json_rate": round(valid_json_n / max(1, len(results)), 4),
        "valid_schema_rate": round(valid_schema_n / max(1, len(results)), 4),
        "completion_tokens": total_comp_tok,
        "wall_sec": round(wall, 3),
        "docs_per_sec": round(len(results) / wall, 3) if wall > 0 else None,
        "decode_tok_s": round(total_comp_tok / wall, 2) if wall > 0 and total_comp_tok > 0 else None,
        "peak_mem_gb": round(peak_gb, 3),
    }
    return results, stats


@dataclass(frozen=True)
class LoRATrainConfig:
    model_dir: str = "4b"
    rank: int = 16
    lora_alpha: float = 32.0
    lora_start_layer: int = 16
    max_prompt_tokens: int = 1536
    epochs: int = 1
    max_steps: int = 0
    grad_accum_steps: int = 8
    lr: float = 1.5e-4
    min_lr_ratio: float = 0.1
    warmup_ratio: float = 0.06
    weight_decay: float = 0.01
    grad_clip_norm: float = 1.0
    target_per_genre: int = 220
    max_per_genre: int = 280
    non_usable_target_each: int = 24
    include_specialist_ratio: float = 0.0
    bucket_target_overrides: Mapping[str, int] | None = None
    boundary_upsample_targets: Mapping[str, int] | None = None
    exclude_single_genre_qfr_packets: bool = False
    interleave_buckets: bool = False
    init_adapter: str | None = None
    seed: int = 20261127
    log_every: int = 10
    save_every: int = 100
    ce_chunk_tokens: int = 64


def train_qwen3_student_lora(
    train_examples: Sequence[Mapping[str, Any]],
    out_dir: str | Path,
    cfg: LoRATrainConfig | None = None,
    *,
    check_preflight: bool = True,
) -> dict[str, Any]:
    """Train `R2` Hybrid GDN LoRA on `Qwen3.5-4B-OptiQ-4bit` with answer-only cross-entropy."""
    if check_preflight:
        pre = check_local_gpu_preflight()
        if not pre["ok"]:
            raise RuntimeError(f"GPU preflight check failed: {pre['errors']}")

    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim
    from fast_qwen3 import FastQwen3Model, FastQwen3Tokenizer, resolve_paths

    tcfg = cfg or LoRATrainConfig()
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    paths = resolve_paths()
    mdir = paths.resolve_model_dir(tcfg.model_dir, local_files_only=True)
    tok_path = paths.resolve_tokenizer_json(mdir)
    model, _ = FastQwen3Model.from_pretrained(
        mdir,
        enable_fusion=True,
        load_mtp_tensors=False,
        allow_oversubscribe=False,
        enable_mpp_linear=False,
    )
    tok = FastQwen3Tokenizer(tok_path, full_vocab_size=int(model.cfg.vocab_size))

    # Keep MLX buffer cache bounded during long runs to avoid Metal swap/memory bloat.
    if hasattr(mx, "set_cache_limit"):
        mx.set_cache_limit(128 << 20)
    mx.reset_peak_memory()

    stem_dims = select_r2_lora_stems(
        model._lora_stem_dims(),
        lora_start_layer=tcfg.lora_start_layer,
        num_layers=int(model.cfg.num_hidden_layers),
    )
    if not stem_dims:
        raise ValueError(f"No R2 LoRA stems selected for lora_start_layer={tcfg.lora_start_layer}")

    scale = float(tcfg.lora_alpha) / float(tcfg.rank)
    rng_np_seed = tcfg.seed
    mx.random.seed(rng_np_seed)
    lora_params: dict[str, tuple[Any, Any]] = {}
    trainable_params = 0
    loaded_init: dict[str, Any] = {}
    if tcfg.init_adapter:
        init_p = Path(tcfg.init_adapter).expanduser()
        sf_path = (init_p / "adapters.safetensors") if init_p.is_dir() else init_p
        if not sf_path.is_file():
            raise FileNotFoundError(f"Missing init_adapter weights: {sf_path}")
        loaded_init = dict(mx.load(str(sf_path)))

    for stem, (in_d, out_d) in sorted(stem_dims.items()):
        ka, kb = f"{stem}.lora_A.weight", f"{stem}.lora_B.weight"
        if ka in loaded_init and kb in loaded_init:
            la = loaded_init[ka].astype(mx.bfloat16)
            lb = loaded_init[kb].astype(mx.bfloat16)
        else:
            bound = 1.0 / math.sqrt(float(in_d))
            la = mx.random.uniform(-bound, bound, shape=(tcfg.rank, in_d), dtype=mx.bfloat16)
            lb = mx.zeros((out_d, tcfg.rank), dtype=mx.bfloat16)
        lora_params[stem] = (la, lb)
        trainable_params += tcfg.rank * (in_d + out_d)
    mx.eval(lora_params)

    # Pre-encode epochs cleanly using balanced schedules.
    encoded_samples: list[tuple[list[int], list[int], str]] = []
    for epoch_idx in range(max(1, tcfg.epochs)):
        sched = build_genre_balanced_sft_schedule(
            train_examples,
            seed=tcfg.seed + epoch_idx,
            target_per_genre=tcfg.target_per_genre,
            max_per_genre=tcfg.max_per_genre,
            non_usable_target_each=tcfg.non_usable_target_each,
            include_specialist_ratio=tcfg.include_specialist_ratio,
            bucket_target_overrides=tcfg.bucket_target_overrides,
            boundary_upsample_targets=tcfg.boundary_upsample_targets,
            exclude_single_genre_qfr_packets=tcfg.exclude_single_genre_qfr_packets,
            interleave_buckets=tcfg.interleave_buckets,
        )
        for ex in sched:
            p_ids = tok.encode_chat(
                str(ex["user_prompt"]),
                system_prompt=str(ex["system_prompt"]),
                enable_thinking=False,
            )
            p_ids = truncate_prompt_keeping_head_tail(p_ids, tcfg.max_prompt_tokens)
            a_ids = tok.encode(str(ex["target_json"]), add_special_tokens=False) + [tok.eos_token_id]
            encoded_samples.append((p_ids, a_ids, _label_bucket(ex)))

    if not encoded_samples:
        raise ValueError("No training samples encoded.")

    total_micro = len(encoded_samples)
    planned_opt_steps = max(1, math.ceil(total_micro / max(1, tcfg.grad_accum_steps)))
    if tcfg.max_steps > 0:
        planned_opt_steps = min(planned_opt_steps, int(tcfg.max_steps))

    warmup_steps = max(1, int(round(planned_opt_steps * tcfg.warmup_ratio)))

    def _lr_for_step(step_idx: int) -> float:
        if step_idx < warmup_steps:
            return tcfg.lr * float(step_idx + 1) / float(warmup_steps)
        prog = (step_idx - warmup_steps) / float(max(1, planned_opt_steps - warmup_steps))
        prog = min(1.0, max(0.0, prog))
        cos_w = 0.5 * (1.0 + math.cos(math.pi * prog))
        return tcfg.lr * (tcfg.min_lr_ratio + (1.0 - tcfg.min_lr_ratio) * cos_w)

    optimizer = optim.AdamW(learning_rate=tcfg.lr, weight_decay=tcfg.weight_decay)

    def _forward_hidden_stopped(ids_mx: Any) -> Any:
        h = model.embed_tokens(ids_mx)
        for idx, layer in enumerate(model.layers):
            if tcfg.lora_start_layer > 0 and idx == tcfg.lora_start_layer:
                h = mx.stop_gradient(h)
            h = layer(h, None, attn_mask="causal")
        return model.norm(h)

    def _sample_loss(params_dict: Mapping[str, tuple[Any, Any]], ids_mx: Any, p_len: int, y_mx: Any) -> Any:
        lora_map = {s: (pair[0], pair[1], scale) for s, pair in params_dict.items()}
        model.apply_lora_tensors(lora_map)
        h = _forward_hidden_stopped(ids_mx)
        ans_len = int(y_mx.shape[0])
        h_ans = h[0, p_len - 1 : p_len + ans_len - 1, :]
        total_ce = mx.array(0.0, dtype=mx.float32)
        chunk = max(32, int(tcfg.ce_chunk_tokens))
        for off in range(0, ans_len, chunk):
            end = min(ans_len, off + chunk)
            logits = model.project_logits(h_ans[off:end, :], full_vocab=True).astype(mx.float32)
            total_ce = total_ce + nn.losses.cross_entropy(logits, y_mx[off:end], reduction="sum")
        return total_ce / float(ans_len)

    loss_and_grad = mx.value_and_grad(_sample_loss, argnums=0)

    accum_grads: dict[str, tuple[Any, Any]] | None = None
    accum_count = 0
    accum_loss_sum = 0.0
    opt_step = 0
    micro_tokens = 0
    t_train0 = time.perf_counter()
    history: list[dict[str, Any]] = []

    def _zero_like_lora() -> dict[str, tuple[Any, Any]]:
        return {s: (mx.zeros_like(a), mx.zeros_like(b)) for s, (a, b) in lora_params.items()}

    def _apply_step(step_num: int, grads_tree: dict[str, tuple[Any, Any]], denom: int, avg_loss: float) -> None:
        scaled = {s: (ga / float(denom), gb / float(denom)) for s, (ga, gb) in grads_tree.items()}
        clipped, grad_norm = optim.clip_grad_norm(scaled, tcfg.grad_clip_norm)
        optimizer.learning_rate = mx.array(_lr_for_step(step_num), dtype=mx.float32)
        updated = optimizer.apply_gradients(clipped, lora_params)
        lora_params.update(updated)
        mx.eval(lora_params, optimizer.state, grad_norm)
        model.clear_lora_adapters()
        elapsed = time.perf_counter() - t_train0
        rec = {
            "step": step_num,
            "loss": round(avg_loss, 4),
            "grad_norm": round(float(grad_norm.item()), 4),
            "lr": round(float(_lr_for_step(step_num)), 7),
            "tok_s": round(micro_tokens / max(1e-6, elapsed), 1),
            "peak_mem_gb": round(mx.get_peak_memory() / float(1 << 30), 3),
            "elapsed_sec": round(elapsed, 2),
        }
        history.append(rec)
        if step_num % max(1, tcfg.log_every) == 0 or step_num == planned_opt_steps or step_num == 1:
            print(f"[SFT step {step_num}/{planned_opt_steps}] {json.dumps(rec)}", flush=True)

    accum_grads = _zero_like_lora()
    trained_micro_samples = 0
    for _sample_idx, (p_ids, a_ids, _bucket) in enumerate(encoded_samples):
        if opt_step >= planned_opt_steps:
            break
        full_ids = p_ids + a_ids
        ids_mx = mx.array([full_ids], dtype=mx.int32)
        y_mx = mx.array(a_ids, dtype=mx.int32)
        loss_val, grads = loss_and_grad(lora_params, ids_mx, len(p_ids), y_mx)
        mx.eval(loss_val, grads)
        model.clear_lora_adapters()

        trained_micro_samples += 1
        accum_loss_sum += float(loss_val.item())
        accum_count += 1
        micro_tokens += len(full_ids)
        accum_grads = {
            s: (accum_grads[s][0] + grads[s][0], accum_grads[s][1] + grads[s][1])
            for s in lora_params
        }
        mx.eval(accum_grads)
        mx.clear_cache()

        if accum_count >= tcfg.grad_accum_steps:
            opt_step += 1
            _apply_step(opt_step, accum_grads, accum_count, accum_loss_sum / float(accum_count))
            accum_grads = _zero_like_lora()
            accum_count = 0
            accum_loss_sum = 0.0
            mx.clear_cache()

            if tcfg.save_every > 0 and opt_step % tcfg.save_every == 0 and opt_step < planned_opt_steps:
                _save_peft_lora_adapter(
                    out_root / f"step_{opt_step:04d}",
                    lora_params,
                    rank=tcfg.rank,
                    lora_alpha=tcfg.lora_alpha,
                    meta={"step": opt_step, "history_tail": history[-5:]},
                )

    if accum_count > 0 and opt_step < planned_opt_steps:
        opt_step += 1
        _apply_step(opt_step, accum_grads, accum_count, accum_loss_sum / float(accum_count))

    total_wall = time.perf_counter() - t_train0
    peak_gb = mx.get_peak_memory() / float(1 << 30)
    summary = {
        "model": "Qwen3.5-4B-OptiQ-4bit",
        "r2_lora_stems": len(lora_params),
        "trainable_params": trainable_params,
        "lora_start_layer": tcfg.lora_start_layer,
        "rank": tcfg.rank,
        "lora_alpha": tcfg.lora_alpha,
        "optimizer_steps": opt_step,
        "micro_samples": len(encoded_samples),
        "scheduled_samples": len(encoded_samples),
        "trained_micro_samples": trained_micro_samples,
        "total_tokens": micro_tokens,
        "wall_sec": round(total_wall, 2),
        "tok_s": round(micro_tokens / max(1e-6, total_wall), 1),
        "peak_mem_gb": round(peak_gb, 3),
        "final_loss": history[-1]["loss"] if history else None,
        "history": history,
    }
    _save_peft_lora_adapter(
        out_root / "final",
        lora_params,
        rank=tcfg.rank,
        lora_alpha=tcfg.lora_alpha,
        meta=summary,
    )
    (out_root / "train_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


__all__ = [
    "GENRE_TO_FAMILY_MAP",
    "ISO_DATE_JSON_SCHEMA_PATTERN",
    "LoRATrainConfig",
    "NON_USABLE_STATUSES",
    "PRIMARY_GENRES_14",
    "R2_HYBRID_TARGET_STEM_SUFFIXES",
    "_classify_round3_boundary_tags",
    "bounded_core_decoding_schema",
    "build_genre_balanced_sft_schedule",
    "check_local_gpu_preflight",
    "load_jsonl",
    "normalize_predicted_core_payload",
    "run_gemma4_baseline_batch",
    "run_qwen3_inference_batch",
    "run_tfidf_512_encoder_probe",
    "sanitize_decoded_core_grounding",
    "select_r2_lora_stems",
    "stratified_dev_sample",
    "train_qwen3_student_lora",
    "truncate_prompt_keeping_head_tail",
]

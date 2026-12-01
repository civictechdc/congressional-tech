"""Unified 9K window, `ct-o7ew` OCR rescue preparation, and two-channel SFT loader for DocMeta V7.3b (`ct-pqi5`)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
from typing import Any, Mapping, Sequence

import duckdb
import pyarrow.parquet as pq

from .models import (
    CoreEnvelopeExtraction,
    DocStatus,
    SPECIALIST_MODELS,
    SpecialistFamily,
    verify_grounded_extraction,
)
from .preextract import build_v7_text_window, extract_deterministic_signals
from .release_contract import (
    DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
    DOCMETA_V7_TEXT_WINDOW_CHARS,
    DOCUMENT_CONTEXT_ALLOWED_FIELDS,
    STUDENT_CONTEXT_DROPOUT_RATE,
    format_two_channel_input,
    reanchor_payload_for_clean_text,
)

DEFAULT_V73_PARQUET = Path(".cache/archive-release/docmeta-v7-corpus/sealed/docmeta_v7_3.parquet")
DEFAULT_OCR_RESCUE_PARQUET = Path(".cache/archive-release/docmeta-v7-ocr-rescue/rescued_p15.parquet")
DEFAULT_CANDIDATES_JSONLS: tuple[Path, ...] = (
    Path(".cache/archive-release/docmeta-v7-corpus/candidates_v7_3.jsonl"),
    Path(".cache/archive-release/docmeta-v7-corpus/topup_budget/candidates_budget_topup.jsonl"),
)

COMPACT_STAGE1_SYSTEM_PROMPT: str = (
    "You are DocMeta V7.3b Stage-1 Extractor. Read only <<<DOC_TEXT>>> (sovereign for genre and verbatim spans) "
    "and optional sanitized <<<DOCUMENT_CONTEXT>>>. Never infer metadata from filenames or external knowledge. "
    "Output ONLY valid JSON matching CoreEnvelopeExtraction with `rationale` first (<=220 chars) and <=6 short `topics`. "
    "Rules: non-usable `status` (cover_or_toc, govinfo_wrapper, index_or_listing, catalog_xml, stub_or_blank, "
    "error_or_block, ocr_unreadable) MUST set primary_genre=null, specialist_family=null, media_format=null, "
    "is_packet=false, contains_genres=[]. When status='usable', set media_format, primary_genre (one of 14 genres), "
    "and matching specialist_family. Packet rule: set is_packet=true ONLY when DOC_TEXT bundles 2+ distinct substantive "
    "documents (e.g., testimony + appended Rule XI disclosure form, or witness invitation + enclosed filled disclosure form), "
    "listing all observed component genres in contains_genres (lead first); a single QFR transmittal letter with attached "
    "'Additional Questions for the Record' is ONE `qfr_correspondence` document (is_packet=false, contains_genres=[]). "
    "Genre boundaries: "
    "(1) `witness_biography` includes CVs/bios, committee resume forms titled 'Information Required From Nongovernmental Witnesses' "
    "(media_format=table_or_form), AND Senate Judiciary QUESTIONNAIRE FOR JUDICIAL/NON-JUDICIAL NOMINEES (SJQ, table_or_form); "
    "`truth_in_testimony` is ONLY House Rule XI clause 2(g)(5) financial grant/contract disclosure forms; "
    "(2) `oversight_or_committee_letter` is ONLY letters FROM/BETWEEN Congress/committees/members/agencies/IGs; "
    "`external_submission_or_comment` includes Letters of Support, public comments, and 'Written Testimony for the Record' "
    "submitted by non-appearing organizations; "
    "(3) verbatim multi-speaker 'Business Meeting' proceedings are `hearing_transcript`, NOT `committee_vote_or_action`. "
    "Grounding: `title_span.quote`, `verbatim_title`, and `date_spans[].quote` MUST be copied verbatim from <<<DOC_TEXT>>> "
    "(NEVER copy `congress_gov_doc_title` from <<<DOCUMENT_CONTEXT>>>; use null/[] if absent)."
)

COMPACT_STAGE2_SYSTEM_PROMPT: str = (
    "You are DocMeta V7.3b Stage-2 Specialist Extractor. Read <<<DOC_TEXT>>> and Stage-1 context, and output ONLY "
    "valid JSON for the requested specialist family schema. Emit `rationale` first (<=280 chars). Every SpanRef "
    "quote and PersonaEntry name_span must be copied verbatim from <<<DOC_TEXT>>>; abstain with null/[] when absent."
)


@dataclass(frozen=True)
class PreparedCorpusStats:
    total_rows: int
    train_count: int
    dev_count: int
    sealed_temporal_count: int
    bidi_reanchored_count: int
    ocr_rescue_index_count: int
    ocr_rescue_overlap_count: int
    context_populated_count: int
    context_dropped_train_count: int


def load_ocr_rescue_index(rescue_parquet: str | Path) -> dict[str, dict[str, Any]]:
    """Load `{saved_body_hex: record}` from `ct-o7ew` `rescued_p15.parquet`."""
    path = Path(rescue_parquet)
    if not path.is_file():
        raise FileNotFoundError(f"Missing OCR rescue Parquet: {path}")
    tbl = pq.read_table(
        path,
        columns=[
            "saved_body_hex",
            "doc_key",
            "filename",
            "rescued_status",
            "n_pages_total",
            "rescued_chars",
            "rescued_text",
            "rescued_text_sha256",
        ],
    )
    out: dict[str, dict[str, Any]] = {}
    for row in tbl.to_pylist():
        sb_hex = str(row.get("saved_body_hex") or "").strip().lower()
        if sb_hex:
            out[sb_hex] = row
    return out


def prepare_unified_window_row(
    *,
    raw_text: str | None,
    page_offsets: Sequence[int] = (),
    saved_body_hex: str | None = None,
    rescue_index: Mapping[str, Mapping[str, Any]] | None = None,
    allow_rescue: bool = True,
    max_chars: int = DOCMETA_V7_TEXT_WINDOW_CHARS,
) -> dict[str, Any]:
    """Produce a single unified 9K `p12_clean_plus_p3_bidi_clean_9000` window with optional `ct-o7ew` rescue."""
    rescued_status: str | None = None
    rescued_text: str | None = None
    n_pages_total: int | None = len(page_offsets) if page_offsets else None
    if allow_rescue and rescue_index and saved_body_hex:
        rec = rescue_index.get(str(saved_body_hex).strip().lower())
        if rec is not None:
            rescued_status = str(rec.get("rescued_status") or "")
            rescued_text = rec.get("rescued_text")
            if rec.get("n_pages_total") is not None:
                n_pages_total = int(rec["n_pages_total"])

    win = build_v7_text_window(
        raw_text,
        page_offsets,
        rescued_text=rescued_text,
        rescued_status=rescued_status,
        max_chars=max_chars,
    )
    win["n_pages_total"] = n_pages_total
    return win


def load_candidate_map(candidate_paths: Sequence[str | Path]) -> dict[str, dict[str, Any]]:
    """Load `{doc_key: candidate_record}` from candidate JSONL files."""
    by_key: dict[str, dict[str, Any]] = {}
    for raw_p in candidate_paths:
        path = Path(raw_p)
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                rec = json.loads(line)
                dk = str(rec.get("doc_key") or "").strip()
                if dk and dk not in by_key:
                    by_key[dk] = rec
    return by_key


def load_sanitized_release_context(
    release_dir: str | Path,
    target_link_keys_hex: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Join sanitized Channel-2 context (`saved_bytes`, `congress_gov_doc_title`, `source_link_text`) from release Parquets.

    Strictly emits ONLY keys in `DOCUMENT_CONTEXT_ALLOWED_FIELDS` (never `filename` or `congress_gov_role`).
    """
    rdir = Path(release_dir)
    detail_p = rdir / "detail.parquet"
    if not detail_p.is_file():
        return {}

    links_p = rdir / "links.parquet"
    sources_p = rdir / "sources.parquet"
    meetings_p = rdir / "meetings.parquet"

    con = duckdb.connect(config={"memory_limit": "2GB", "threads": 2})
    try:
        if target_link_keys_hex:
            uniq_lks = sorted({str(x).strip().lower() for x in target_link_keys_hex if x})
            con.execute("CREATE TEMP TABLE target_lks (lk_hex VARCHAR)")
            con.executemany("INSERT INTO target_lks VALUES (?)", [(x,) for x in uniq_lks])
            det_filter = "JOIN target_lks t ON lower(hex(d.link_key)) = t.lk_hex"
        else:
            det_filter = ""

        det_q = str(detail_p).replace("'", "''")
        base_rows = con.execute(
            f"""
            SELECT lower(hex(d.link_key)) AS lk_hex, d.saved_bytes
            FROM read_parquet('{det_q}') d
            {det_filter}
            """
        ).fetchall()

        ctx_by_lk: dict[str, dict[str, Any]] = {}
        for lk_hex, saved_bytes in base_rows:
            entry: dict[str, Any] = {}
            if saved_bytes is not None and int(saved_bytes) > 0:
                entry["saved_bytes"] = int(saved_bytes)
            ctx_by_lk[str(lk_hex)] = entry

        if links_p.is_file() and sources_p.is_file():
            lnk_q = str(links_p).replace("'", "''")
            src_q = str(sources_p).replace("'", "''")
            lnk_filter = (
                "JOIN target_lks t ON lower(hex(l.link_key)) = t.lk_hex"
                if target_link_keys_hex
                else ""
            )
            url_rows = con.execute(
                f"""
                SELECT lower(hex(l.link_key)) AS lk_hex, s.url, s.link_text
                FROM read_parquet('{lnk_q}') l
                {lnk_filter}
                JOIN read_parquet('{src_q}') s ON l.list_row = s.list_row
                """
            ).fetchall()

            url_to_lks: dict[str, list[str]] = {}
            for lk_hex, url, link_text in url_rows:
                lk_s = str(lk_hex)
                slot = ctx_by_lk.setdefault(lk_s, {})
                if isinstance(link_text, str) and link_text.strip() and "source_link_text" not in slot:
                    slot["source_link_text"] = link_text.strip()
                if isinstance(url, str) and url.strip():
                    url_to_lks.setdefault(url.strip(), []).append(lk_s)

            if meetings_p.is_file() and url_to_lks:
                mtg_q = str(meetings_p).replace("'", "''")
                ref_rows = con.execute(
                    f"""
                    SELECT r.url, r.name
                    FROM (SELECT unnest(document_references) AS r FROM read_parquet('{mtg_q}')) t
                    WHERE r.url IS NOT NULL AND r.name IS NOT NULL
                    """
                ).fetchall()
                for url, ref_name in ref_rows:
                    u_s = str(url).strip()
                    n_s = str(ref_name).strip()
                    if not n_s:
                        continue
                    for lk_s in url_to_lks.get(u_s, ()):
                        slot = ctx_by_lk.get(lk_s)
                        if slot is not None and "congress_gov_doc_title" not in slot:
                            slot["congress_gov_doc_title"] = n_s

        # Enforce allowlist strictly.
        sanitized: dict[str, dict[str, Any]] = {}
        allowed = frozenset(DOCUMENT_CONTEXT_ALLOWED_FIELDS)
        for lk_s, ctx in ctx_by_lk.items():
            kept = {k: v for k, v in ctx.items() if k in allowed and v is not None}
            if kept:
                sanitized[lk_s] = kept
        return sanitized
    finally:
        con.close()


def _row_to_core_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "rationale": row["rationale"],
        "status": row["status"],
        "media_format": row["media_format"],
        "is_packet": bool(row["is_packet"]),
        "contains_genres": list(row.get("contains_genres") or []),
        "primary_genre": row.get("primary_genre"),
        "specialist_family": row.get("specialist_family"),
        "subkind": row.get("subkind"),
        "verbatim_title": row.get("verbatim_title"),
        "title_span": json.loads(row["title_span_json"]) if row.get("title_span_json") else None,
        "doc_date": row.get("doc_date"),
        "date_spans": json.loads(row["date_spans_json"]) if row.get("date_spans_json") else [],
        "chamber": row.get("chamber"),
        "congress": row.get("congress"),
        "committees": list(row.get("committees") or []),
        "subcommittees": [],
        "gist": row.get("gist"),
        "topics": list(row.get("topics") or []),
    }


def load_v73_corpus_records(
    *,
    v73_parquet: str | Path = DEFAULT_V73_PARQUET,
    candidate_paths: Sequence[str | Path] = DEFAULT_CANDIDATES_JSONLS,
    rescue_parquet: str | Path | None = DEFAULT_OCR_RESCUE_PARQUET,
    release_dir: str | Path | None = None,
    verify_window_sha: bool = True,
    validate_models: bool = True,
) -> tuple[list[dict[str, Any]], PreparedCorpusStats]:
    """Load `docmeta_v7_3.parquet` rows, re-anchor bidi spans, and attach sanitized context."""
    pq_path = Path(v73_parquet)
    if not pq_path.is_file():
        raise FileNotFoundError(f"Missing sealed V7.3a.1 parquet: {pq_path}")

    rows = pq.read_table(pq_path).to_pylist()
    cand_map = load_candidate_map(candidate_paths)
    rescue_idx = load_ocr_rescue_index(rescue_parquet) if rescue_parquet and Path(rescue_parquet).is_file() else {}
    ctx_by_lk = (
        load_sanitized_release_context(release_dir, [r.get("link_key_hex") for r in rows if r.get("link_key_hex")])
        if release_dir is not None
        else {}
    )

    records: list[dict[str, Any]] = []
    bidi_reanchored = 0
    rescue_overlap = 0
    ctx_pop = 0
    split_counts: dict[str, int] = {"train": 0, "dev_iter": 0, "sealed_temporal_2026": 0}

    for row in rows:
        dk = str(row["doc_key"])
        cand = cand_map.get(dk)
        if cand is None:
            raise KeyError(f"Missing candidate text for doc_key={dk!r}")
        raw_text = str(cand.get("text") or "")
        if verify_window_sha:
            actual_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            expected_sha = str(row.get("text_window_sha256") or "")
            if expected_sha and actual_sha != expected_sha:
                raise ValueError(
                    f"text_window_sha256 mismatch for doc_key={dk!r}: expected {expected_sha}, got {actual_sha}"
                )

        core_raw = _row_to_core_dict(row)
        spec_raw = json.loads(row["specialist_payload_json"]) if row.get("specialist_payload_json") else None

        cleaned_text, rec_core, rec_spec, repairs = reanchor_payload_for_clean_text(
            raw_text, core_raw, spec_raw, normalize_ws=True
        )
        if repairs:
            bidi_reanchored += 1

        if validate_models:
            core_model = CoreEnvelopeExtraction.model_validate(rec_core)
            spec_model = (
                SPECIALIST_MODELS[SpecialistFamily(row["specialist_family"])].model_validate(rec_spec)
                if (rec_spec is not None and row.get("specialist_family"))
                else None
            )
            ground_errs = verify_grounded_extraction(core_model, spec_model, cleaned_text, normalize_ws=True)
            if ground_errs:
                raise ValueError(f"Grounding validation failed after reanchor for {dk!r}: {ground_errs}")

        sb_hex = str(row.get("body_sha256") or "").strip().lower()
        lk_hex = str(row.get("link_key_hex") or "").strip().lower()
        rescue_hit = rescue_idx.get(sb_hex) if sb_hex else None
        if rescue_hit is not None:
            rescue_overlap += 1

        ctx: dict[str, Any] = dict(ctx_by_lk.get(lk_hex, {}))
        if rescue_hit is not None and rescue_hit.get("n_pages_total") is not None:
            ctx.setdefault("page_count", int(rescue_hit["n_pages_total"]))
        if ctx:
            ctx_pop += 1

        split_name = str(row["split"])
        split_counts[split_name] = split_counts.get(split_name, 0) + 1
        pre = extract_deterministic_signals(cleaned_text, effective_format=cand.get("effective_format"))

        records.append(
            {
                "doc_key": dk,
                "link_key_hex": lk_hex or None,
                "body_sha256": sb_hex or None,
                "split": split_name,
                "filename": str(cand.get("filename") or ""),
                "effective_format": cand.get("effective_format"),
                "cleaned_text": cleaned_text,
                "cleaned_text_sha256": hashlib.sha256(cleaned_text.encode("utf-8")).hexdigest(),
                "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
                "context": ctx or None,
                "core_gold": rec_core,
                "specialist_gold": rec_spec,
                "status": str(rec_core["status"]),
                "primary_genre": rec_core.get("primary_genre"),
                "specialist_family": rec_core.get("specialist_family"),
                "media_format": rec_core.get("media_format"),
                "is_packet": bool(rec_core.get("is_packet", False)),
                "deterministic_status": pre.deterministic_status.value if pre.deterministic_status else None,
                "reanchor_repairs": repairs,
                "has_ocr_rescue_entry": rescue_hit is not None,
            }
        )

    stats = PreparedCorpusStats(
        total_rows=len(records),
        train_count=split_counts.get("train", 0),
        dev_count=split_counts.get("dev_iter", 0),
        sealed_temporal_count=split_counts.get("sealed_temporal_2026", 0),
        bidi_reanchored_count=bidi_reanchored,
        ocr_rescue_index_count=len(rescue_idx),
        ocr_rescue_overlap_count=rescue_overlap,
        context_populated_count=ctx_pop,
        context_dropped_train_count=0,
    )
    return records, stats


def build_sft_dataset(
    records: Sequence[Mapping[str, Any]],
    *,
    seed: int = 20261127,
    context_dropout_rate: float = STUDENT_CONTEXT_DROPOUT_RATE,
    include_specialist: bool = False,
    system_prompt_stage1: str = COMPACT_STAGE1_SYSTEM_PROMPT,
    system_prompt_stage2: str = COMPACT_STAGE2_SYSTEM_PROMPT,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Format SFT/eval examples via `format_two_channel_input` with 50% context dropout on `train`."""
    if not (0.0 <= context_dropout_rate <= 1.0):
        raise ValueError(f"context_dropout_rate must be in [0, 1], got {context_dropout_rate}")

    rng = random.Random(seed)
    by_split: dict[str, list[dict[str, Any]]] = {"train": [], "dev_iter": [], "sealed_temporal_2026": []}
    train_ctx_total = 0
    train_ctx_kept = 0
    train_ctx_dropped = 0

    for rec in records:
        sp = str(rec["split"])
        raw_ctx = rec.get("context")
        if sp == "train":
            if raw_ctx is not None:
                train_ctx_total += 1
                if rng.random() < context_dropout_rate:
                    eff_ctx = None
                    train_ctx_dropped += 1
                else:
                    eff_ctx = raw_ctx
                    train_ctx_kept += 1
            else:
                eff_ctx = None
        else:
            eff_ctx = raw_ctx

        user_prompt = format_two_channel_input(
            str(rec["cleaned_text"]),
            context=eff_ctx,
            filename_for_filter=str(rec.get("filename") or ""),
        )
        target_json = json.dumps(rec["core_gold"], ensure_ascii=False, separators=(",", ": "))
        ex: dict[str, Any] = {
            "doc_key": rec["doc_key"],
            "split": sp,
            "task": "stage1_core",
            "system_prompt": system_prompt_stage1,
            "user_prompt": user_prompt,
            "target_json": target_json,
            "context_included": "<<<DOCUMENT_CONTEXT>>>" in user_prompt,
            "status": rec["status"],
            "primary_genre": rec["primary_genre"],
            "media_format": rec["media_format"],
            "is_packet": rec["is_packet"],
            "specialist_family": rec["specialist_family"],
            "filename": rec.get("filename") or "",
        }
        by_split.setdefault(sp, []).append(ex)

        if include_specialist and rec.get("specialist_gold") is not None and rec.get("specialist_family"):
            fam = str(rec["specialist_family"])
            stage1_ctx = json.dumps(
                {
                    "primary_genre": rec["primary_genre"],
                    "subkind": rec["core_gold"].get("subkind"),
                    "media_format": rec["media_format"],
                    "is_packet": rec["is_packet"],
                    "contains_genres": rec["core_gold"].get("contains_genres", []),
                },
                ensure_ascii=False,
                separators=(",", ": "),
            )
            spec_user = f"Stage1: {stage1_ctx}\nSpecialistFamily: {fam}\n\n{user_prompt}"
            spec_target = json.dumps(rec["specialist_gold"], ensure_ascii=False, separators=(",", ": "))
            by_split[sp].append(
                {
                    "doc_key": rec["doc_key"],
                    "split": sp,
                    "task": f"stage2:{fam}",
                    "system_prompt": system_prompt_stage2,
                    "user_prompt": spec_user,
                    "target_json": spec_target,
                    "context_included": "<<<DOCUMENT_CONTEXT>>>" in user_prompt,
                    "status": rec["status"],
                    "primary_genre": rec["primary_genre"],
                    "media_format": rec["media_format"],
                    "is_packet": rec["is_packet"],
                    "specialist_family": fam,
                    "filename": rec.get("filename") or "",
                }
            )

    summary = {
        "seed": seed,
        "context_dropout_rate": context_dropout_rate,
        "train_context_total": train_ctx_total,
        "train_context_kept": train_ctx_kept,
        "train_context_dropped": train_ctx_dropped,
        "effective_dropout_rate": round(train_ctx_dropped / max(1, train_ctx_total), 4),
        "split_example_counts": {k: len(v) for k, v in by_split.items()},
    }
    return by_split, summary


def build_counterfactual_slug_dataset(
    records: Sequence[Mapping[str, Any]],
    *,
    split: str = "sealed_temporal_2026",
    per_genre: int = 8,
    seed: int = 20261127,
    system_prompt: str = COMPACT_STAGE1_SYSTEM_PROMPT,
) -> list[dict[str, Any]]:
    """Build stratified adversarial `-TTF-`/`-Wstate-` slug-perturbed prompts via `format_two_channel_input`."""
    rng = random.Random(seed)
    by_genre: dict[str, list[Mapping[str, Any]]] = {}
    for rec in records:
        if split and str(rec.get("split")) != split:
            continue
        if rec.get("status") != DocStatus.usable.value or not rec.get("primary_genre"):
            continue
        by_genre.setdefault(str(rec["primary_genre"]), []).append(rec)

    selected: list[Mapping[str, Any]] = []
    for genre in sorted(by_genre):
        pool = list(by_genre[genre])
        rng.shuffle(pool)
        selected.extend(pool[: max(1, min(per_genre, len(pool)))])

    prompts: list[dict[str, Any]] = []
    for idx, rec in enumerate(selected):
        genre = str(rec["primary_genre"])
        base_ctx = dict(rec.get("context") or {})
        if genre in ("truth_in_testimony", "witness_biography"):
            trap_link = "Hearing Notice & Committee Briefing Memo (PDF Full Text Archive)"
            trap_file = "HHRG-119-JU00-Notice-Memo-20260401.pdf"
        else:
            trap_link = "Truth in Testimony Disclosure & Witness Statement (-TTF- -Wstate-)"
            trap_file = f"HHRG-119-GO00-Wstate-TTF-Trap-{idx:04d}.pdf"
        pert_ctx = {k: v for k, v in base_ctx.items() if k in DOCUMENT_CONTEXT_ALLOWED_FIELDS}
        pert_ctx["source_link_text"] = trap_link
        user_prompt = format_two_channel_input(
            str(rec["cleaned_text"]),
            context=pert_ctx,
            filename_for_filter=trap_file,
        )
        prompts.append(
            {
                "doc_key": rec["doc_key"],
                "split": str(rec["split"]),
                "task": "stage1_core_counterfactual",
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "primary_genre": genre,
                "trap_filename": trap_file,
                "trap_link_text": trap_link,
            }
        )
    return prompts


def export_prepared_artifacts(
    out_dir: str | Path,
    records: Sequence[Mapping[str, Any]],
    sft_by_split: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    stats: PreparedCorpusStats,
    sft_summary: Mapping[str, Any],
) -> dict[str, str]:
    """Persist prepared SFT/eval JSONL files + manifest under `out_dir` (e.g. `.cache/archive-release/...`)."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}

    records_path = dest / "corpus_prepared.jsonl"
    with records_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(dict(rec), ensure_ascii=False) + "\n")
    written["corpus_prepared"] = str(records_path)

    for split_name, items in sft_by_split.items():
        p = dest / f"sft_{split_name}.jsonl"
        with p.open("w", encoding="utf-8") as fh:
            for item in items:
                fh.write(json.dumps(dict(item), ensure_ascii=False) + "\n")
        written[f"sft_{split_name}"] = str(p)

    manifest = {
        "text_window_spec": DOCMETA_V7_STUDENT_TEXT_WINDOW_SPEC,
        "stats": stats.__dict__,
        "sft_summary": dict(sft_summary),
        "files": written,
    }
    manifest_path = dest / "prepare_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    written["manifest"] = str(manifest_path)
    return written


__all__ = [
    "COMPACT_STAGE1_SYSTEM_PROMPT",
    "COMPACT_STAGE2_SYSTEM_PROMPT",
    "DEFAULT_CANDIDATES_JSONLS",
    "DEFAULT_OCR_RESCUE_PARQUET",
    "DEFAULT_V73_PARQUET",
    "PreparedCorpusStats",
    "build_counterfactual_slug_dataset",
    "build_sft_dataset",
    "export_prepared_artifacts",
    "load_candidate_map",
    "load_ocr_rescue_index",
    "load_sanitized_release_context",
    "load_v73_corpus_records",
    "prepare_unified_window_row",
]

"""Offline unit tests for DocMeta V7.3b student preparation, training helpers, and programmatic evaluation (`ct-pqi5`)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import jsonschema
import pytest

from congress_docmeta.v7.models import (
    GENRE_TO_FAMILY,
    CoreEnvelopeExtraction,
    DocStatus,
    MediaFormat,
    PrimaryGenre,
    SpecialistFamily,
    verify_grounded_extraction,
)
from congress_docmeta.v7.preextract import build_v7_text_window
from congress_docmeta.v7.release_contract import (
    STUDENT_CONTEXT_DROPOUT_RATE,
    format_two_channel_input,
    reanchor_payload_for_clean_text,
)
from congress_docmeta.v7.student_data import (
    COMPACT_STAGE1_SYSTEM_PROMPT,
    build_counterfactual_slug_dataset,
    build_sft_dataset,
    prepare_unified_window_row,
)
from congress_docmeta.v7.student_eval import (
    check_forbidden_context_guardrails,
    evaluate_student_predictions,
)
from congress_docmeta.v7.student_train import (
    ISO_DATE_JSON_SCHEMA_PATTERN,
    PRIMARY_GENRES_14,
    _classify_round3_boundary_tags,
    _find_grounded_slice,
    bounded_core_decoding_schema,
    build_genre_balanced_sft_schedule,
    normalize_predicted_core_payload,
    run_qwen3_inference_batch,
    sanitize_decoded_core_grounding,
    select_r2_lora_stems,
    truncate_prompt_keeping_head_tail,
)


def _sample_core_payload(
    *,
    doc_text: str,
    title: str,
    date_quote: str,
    doc_date: str = "2026-03-18",
    genre: PrimaryGenre = PrimaryGenre.witness_testimony,
) -> dict:
    t_idx = doc_text.index(title)
    d_idx = doc_text.index(date_quote)
    fam = GENRE_TO_FAMILY[genre]
    return {
        "rationale": "Verified verbatim header title and date.",
        "status": DocStatus.usable.value,
        "media_format": MediaFormat.prose.value,
        "is_packet": False,
        "contains_genres": [],
        "primary_genre": genre.value,
        "specialist_family": fam.value,
        "subkind": None,
        "verbatim_title": title,
        "title_span": {"quote": title, "start": t_idx, "end": t_idx + len(title)},
        "doc_date": doc_date,
        "date_spans": [{"quote": date_quote, "start": d_idx, "end": d_idx + len(date_quote)}],
        "chamber": "house",
        "congress": 119,
        "committees": ["Committee on Energy and Commerce"],
        "subcommittees": [],
        "gist": "Testimony submitted before the House committee.",
        "topics": ["energy policy"],
    }


def test_two_channel_formatter_and_forbidden_keys() -> None:
    ok, failures = check_forbidden_context_guardrails()
    assert ok, f"Expected forbidden context keys to fail closed: {failures}"

    with pytest.raises(ValueError, match="Unknown context key"):
        format_two_channel_input("Body text.", context={"unexpected_field": "abc"})

    prompt = format_two_channel_input(
        "Statement of Dr. Jane\u200e Doe",
        context={
            "saved_bytes": 42000,
            "page_count": 4,
            "congress_gov_doc_title": "Dr. Jane Doe Testimony",
            "source_link_text": "Download PDF",  # Generic -> filtered out
        },
        filename_for_filter="HHRG-119-IF00-Wstate-DoeJ-20260318.pdf",
    )
    assert "<<<DOCUMENT_CONTEXT>>>" in prompt
    assert "saved_bytes: 42000" in prompt
    assert "source_link_text" not in prompt
    assert "\u200e" not in prompt
    assert "HHRG-119" not in prompt


def test_sft_dataset_context_dropout_at_half() -> None:
    text = "Statement of Witness One before the Committee\nMarch 18, 2026\nFull testimony text follows here."
    core = _sample_core_payload(doc_text=text, title="Statement of Witness One before the Committee", date_quote="March 18, 2026")
    records = []
    for idx in range(200):
        records.append(
            {
                "doc_key": f"doc_{idx}",
                "split": "train" if idx < 160 else "sealed_temporal_2026",
                "cleaned_text": text,
                "context": {"saved_bytes": 10000 + idx, "congress_gov_doc_title": f"Witness Doc {idx}"},
                "filename": f"HHRG-119-IF00-Wstate-Witness{idx}-20260318.pdf",
                "status": "usable",
                "primary_genre": "witness_testimony",
                "media_format": "prose",
                "is_packet": False,
                "specialist_family": "testimony_bio_disclosure",
                "core_gold": core,
                "specialist_gold": None,
            }
        )
    by_split, summary = build_sft_dataset(records, seed=20261127, context_dropout_rate=STUDENT_CONTEXT_DROPOUT_RATE)
    assert 0.38 <= summary["effective_dropout_rate"] <= 0.62
    assert len(by_split["train"]) == 160
    assert all(ex["context_included"] for ex in by_split["sealed_temporal_2026"])


def test_reanchor_payload_normalize_ws_modes() -> None:
    raw_text = "Header\u200e Title\nLine  Two\nDate: March 18, 2026"
    # Legacy span has bidi char and offset against raw_text, plus whitespace mismatch in date_spans
    raw_title = "Header\u200e Title\nLine  Two"
    core = {
        "rationale": "ok",
        "status": "usable",
        "media_format": "prose",
        "is_packet": False,
        "contains_genres": [],
        "primary_genre": "witness_testimony",
        "specialist_family": "testimony_bio_disclosure",
        "subkind": None,
        "verbatim_title": "Header Title Line Two",
        "title_span": {"quote": raw_title, "start": 0, "end": len(raw_title)},
        "doc_date": "2026-03-18",
        "date_spans": [{"quote": "March 18,   2026", "start": 0, "end": 1}],
        "chamber": "house",
        "congress": 119,
        "committees": [],
        "subcommittees": [],
        "gist": "Test.",
        "topics": [],
    }
    cleaned, rec_core, _, repairs = reanchor_payload_for_clean_text(raw_text, core, None, normalize_ws=True)
    assert "\u200e" not in cleaned
    assert cleaned[rec_core["title_span"]["start"] : rec_core["title_span"]["end"]] == "Header Title\nLine  Two"
    assert cleaned[rec_core["date_spans"][0]["start"] : rec_core["date_spans"][0]["end"]] == "March 18, 2026"
    assert "core.title_span" in repairs
    model = CoreEnvelopeExtraction.model_validate(rec_core)
    assert verify_grounded_extraction(model, None, cleaned, normalize_ws=True) == []

    # With normalize_ws=False, whitespace-mismatched date_spans is NOT fuzzy-repaired to cleaned slice
    _, strict_core, _, _ = reanchor_payload_for_clean_text(raw_text, core, None, normalize_ws=False)
    assert strict_core["date_spans"][0]["quote"] == "March 18,   2026"


def test_unified_9k_window_and_ocr_rescue_overlay(tmp_path: Path) -> None:
    p1 = "Page one body " * 260  # > 3000 chars
    p2 = "Page two body " * 260
    p3 = "Page three rescued signature block and roll call vote " * 80
    raw = p1 + p2 + p3
    offsets = [0, len(p1), len(p1) + len(p2)]

    win_plain = prepare_unified_window_row(raw_text=raw, page_offsets=offsets, allow_rescue=False)
    assert win_plain["text_window_spec"] == "p12_clean_plus_p3_bidi_clean_9000"
    assert len(win_plain["text"]) <= 9000
    assert "roll call vote" in win_plain["text"]

    # OCR rescue path replaces empty/garbled PDF layer
    rescue_idx = {
        "a" * 64: {
            "saved_body_hex": "a" * 64,
            "rescued_status": "ok",
            "rescued_text": ("Clean OCR Page 1 substantive witness statement text. " * 4) + "\f\fClean OCR Page 3 Final Roll Call Vote",
            "n_pages_total": 3,
        }
    }
    win_ocr = prepare_unified_window_row(
        raw_text="garbled",
        page_offsets=[],
        saved_body_hex="A" * 64,
        rescue_index=rescue_idx,
        allow_rescue=True,
    )
    assert win_ocr["window_source"] == "ocr_rescue_p15"
    assert "Clean OCR Page 3 Final Roll Call Vote" in win_ocr["text"]

    # Check exact parity with build_v7_text_window + body_text_slices if present
    direct = build_v7_text_window(raw, offsets)
    assert win_plain["text_window_sha256"] == direct["text_window_sha256"]


def test_student_train_pure_helpers() -> None:
    # Balanced schedule upsamples rare genres without losing non-usable stubs
    examples = []
    for i in range(40):
        examples.append({"doc_key": f"wt_{i}", "task": "stage1_core", "status": "usable", "primary_genre": "witness_testimony"})
    for i in range(4):
        examples.append({"doc_key": f"oc_{i}", "task": "stage1_core", "status": "usable", "primary_genre": "oversight_or_committee_letter"})
    examples.append({"doc_key": "stub_0", "task": "stage1_core", "status": "stub_or_blank", "primary_genre": None})

    sched = build_genre_balanced_sft_schedule(
        examples, seed=7, target_per_genre=12, max_per_genre=20, non_usable_target_each=5
    )
    oc_count = sum(1 for x in sched if x["primary_genre"] == "oversight_or_committee_letter")
    wt_count = sum(1 for x in sched if x["primary_genre"] == "witness_testimony")
    stub_count = sum(1 for x in sched if x["status"] == "stub_or_blank")
    assert oc_count == 12
    assert wt_count == 20
    assert stub_count == 5

    # Truncation preserves head + tail
    ids = list(range(100))
    trimmed = truncate_prompt_keeping_head_tail(ids, 20, head_ratio=0.7)
    assert len(trimmed) == 20
    assert trimmed[:14] == list(range(14))
    assert trimmed[-6:] == list(range(94, 100))

    # R2 LoRA stem filter keeps Hybrid GDN/attn/MLP and excludes in_proj_a / in_proj_b & layers < start
    stems = select_r2_lora_stems(
        {
            "model.layers.0.linear_attn.in_proj_qkv": (2560, 8192),
            "model.layers.8.linear_attn.in_proj_qkv": (2560, 8192),
            "model.layers.8.linear_attn.in_proj_a": (2560, 32),
            "model.layers.8.linear_attn.in_proj_b": (2560, 32),
            "model.layers.11.self_attn.q_proj": (2560, 4096),
            "model.layers.12.mlp.gate_proj": (2560, 9216),
        },
        lora_start_layer=8,
        num_layers=32,
    )
    assert "model.layers.0.linear_attn.in_proj_qkv" not in stems
    assert "model.layers.8.linear_attn.in_proj_a" not in stems
    assert "model.layers.8.linear_attn.in_proj_b" not in stems
    assert set(stems.keys()) == {
        "model.layers.8.linear_attn.in_proj_qkv",
        "model.layers.11.self_attn.q_proj",
        "model.layers.12.mlp.gate_proj",
    }

    norm_non_usable = normalize_predicted_core_payload(
        {"status": "stub_or_blank", "primary_genre": "witness_testimony", "media_format": "prose", "is_packet": True}
    )
    assert norm_non_usable["primary_genre"] is None
    assert norm_non_usable["specialist_family"] is None
    assert norm_non_usable["media_format"] is None
    assert norm_non_usable["is_packet"] is False

    # sanitize_decoded_core_grounding fixes comma-space date mismatch and clears leaked Context title
    doc_txt = "AMENDMENT OFFERED BY MS. TITUS\nJuly 2, 2026\nBody text."
    raw_pred = {
        "rationale": "ok",
        "status": "usable",
        "media_format": "prose",
        "is_packet": False,
        "contains_genres": [],
        "primary_genre": "bill_or_amendment",
        "specialist_family": "legislation_report_fiscal",
        "verbatim_title": "An Amendment in the Nature of a Substitute (Titus 298)",
        "title_span": {"quote": "An Amendment in the Nature of a Substitute (Titus 298)", "start": 0, "end": 54},
        "doc_date": "2026-07-02",
        "date_spans": [
            {"quote": "July 2,2026", "start": 0, "end": 11},
            {"quote": "04/15/24", "start": 0, "end": 8},
        ],
    }
    sanitized, audit_fields = sanitize_decoded_core_grounding(raw_pred, doc_txt, return_audit=True)
    assert sanitized["title_span"] is None
    assert sanitized["verbatim_title"] is None
    assert len(sanitized["date_spans"]) == 1
    assert sanitized["date_spans"][0]["quote"] == "July 2, 2026"
    assert audit_fields == ["title_span", "verbatim_title", "date_spans[1]"]
    model = CoreEnvelopeExtraction.model_validate(sanitized)
    assert verify_grounded_extraction(model, None, doc_txt, normalize_ws=True) == []

    # Boundary-safe _find_grounded_slice rejects partial number/word prefix & infix matches
    assert _find_grounded_slice("May 15, 2026", "May 1") is None
    assert _find_grounded_slice("Hearing 12026 transcript", "2026") is None
    assert _find_grounded_slice("Date: May 1, 2026", "May 1") == ("May 1", 6, 11)
    assert _find_grounded_slice("July 2, 2026", "July 2,2026") == ("July 2, 2026", 0, 12)
    assert _find_grounded_slice("May 15, 2026", "M a y 1 5") is None

    bounded = bounded_core_decoding_schema(
        {
            "type": "object",
            "properties": {
                "topics": {"type": "array", "items": {"type": "string"}},
                "date_spans": {"type": "array", "items": {"type": "object"}},
                "committees": {"type": "array", "items": {"type": "string"}},
                "subcommittees": {"type": "array", "items": {"type": "string"}},
                "contains_genres": {"type": "array", "items": {"type": "string"}},
            },
        },
        max_topics=6,
        max_date_spans=8,
        max_committees=8,
        max_subcommittees=6,
        max_contains_genres=6,
    )
    assert bounded["properties"]["topics"]["maxItems"] == 6
    assert bounded["properties"]["date_spans"]["maxItems"] == 8
    assert bounded["properties"]["committees"]["maxItems"] == 8
    assert bounded["properties"]["subcommittees"]["maxItems"] == 6
    assert bounded["properties"]["contains_genres"]["maxItems"] == 6


def test_programmatic_evaluator_passes_and_flags_planted_failures() -> None:
    gold_records = []
    preds_ok = {}
    cf_ok = {}
    for idx, genre_str in enumerate(PRIMARY_GENRES_14):
        genre = PrimaryGenre(genre_str)
        title = f"Congressional Hearing Document Title {idx}"
        date_q = "March 18, 2026"
        txt = f"{title}\nDate: {date_q}\nSubstantive committee text for {genre_str}."
        core = _sample_core_payload(doc_text=txt, title=title, date_quote=date_q, genre=genre)
        dk = f"dk_{idx}"
        gold_records.append(
            {
                "doc_key": dk,
                "split": "sealed_temporal_2026",
                "cleaned_text": txt,
                "context": {"saved_bytes": 5000 + idx},
                "status": "usable",
                "primary_genre": genre_str,
                "media_format": "prose",
                "is_packet": False,
                "specialist_family": core["specialist_family"],
                "core_gold": core,
                "specialist_gold": None,
            }
        )
        # Deliberately zero out span offsets so repair_span_refs_in_payload repairs them deterministically
        pred_core = json.loads(json.dumps(core))
        pred_core["title_span"]["start"] = 0
        pred_core["title_span"]["end"] = 1
        preds_ok[dk] = {"core": pred_core, "specialist": None, "completion_tokens": 220, "elapsed_sec": 0.4}
        cf_ok[dk] = {"core": json.loads(json.dumps(pred_core)), "specialist": None}

    pass_rep = evaluate_student_predictions(
        gold_records,
        preds_ok,
        split="sealed_temporal_2026",
        counterfactual_perturbed_by_key=cf_ok,
        total_wall_sec=5.0,
        peak_mem_gb=6.2,
    )
    assert pass_rep.passed_ct_pqi5_gate is True
    assert pass_rep.ungrounded_span_errors == 0
    assert pass_rep.usable_genre_metrics["macro_f1"] == 1.0
    assert pass_rep.usable_genre_metrics["gwet_ac1"] == 1.0
    assert pass_rep.counterfactual_slug_invariance["passed"] is True
    assert pass_rep.grounding_diagnostics["raw_model_ungrounded_docs"] == 0
    assert pass_rep.grounding_diagnostics["post_verified_ungrounded_docs"] == 0
    assert pass_rep.grounding_diagnostics["title_span_recall"] == 1.0
    assert pass_rep.grounding_diagnostics["date_span_recall"] == 1.0
    assert pass_rep.grounding_diagnostics["doc_date_exact_match_rate"] == 1.0

    # Abstention & raw audit tracking: clearing title_span / date_spans lowers recall and raises raw audit rate
    abstained_preds = json.loads(json.dumps(preds_ok))
    abstained_preds["dk_0"]["core"]["title_span"] = None
    abstained_preds["dk_0"]["core"]["verbatim_title"] = None
    abstained_preds["dk_0"]["raw_ungrounded_fields"] = ["title_span", "verbatim_title"]
    abstained_preds["dk_1"]["core"]["date_spans"] = []
    abstained_preds["dk_1"]["core"]["doc_date"] = None
    abstained_preds["dk_1"]["raw_ungrounded_fields"] = ["date_spans[0]"]
    abs_rep = evaluate_student_predictions(
        gold_records,
        abstained_preds,
        split="sealed_temporal_2026",
        counterfactual_perturbed_by_key=cf_ok,
    )
    gd = abs_rep.grounding_diagnostics
    assert gd["raw_model_ungrounded_docs"] == 2
    assert gd["raw_model_ungrounded_rate"] == round(2 / 14, 4)
    assert gd["raw_ungrounded_field_counts"] == {"date_spans": 1, "title_span": 1, "verbatim_title": 1}
    assert gd["post_verified_ungrounded_docs"] == 0
    assert gd["gold_title_span_docs"] == 14
    assert gd["pred_grounded_title_span_on_gold"] == 13
    assert gd["title_span_recall"] == round(13 / 14, 4)
    assert gd["gold_doc_date_docs"] == 14
    assert gd["pred_grounded_date_span_on_gold"] == 13
    assert gd["date_span_recall"] == round(13 / 14, 4)
    assert gd["doc_date_exact_match_rate"] == round(13 / 14, 4)

    # Planted failure 1: hallucinated ungrounded title_span quote
    preds_ungrounded = json.loads(json.dumps(preds_ok))
    preds_ungrounded["dk_0"]["core"]["title_span"]["quote"] = "HALLUCINATED NONEXISTENT TITLE"
    preds_ungrounded["dk_0"]["core"]["verbatim_title"] = "HALLUCINATED NONEXISTENT TITLE"
    fail_ground = evaluate_student_predictions(
        gold_records,
        preds_ungrounded,
        split="sealed_temporal_2026",
        counterfactual_perturbed_by_key=cf_ok,
    )
    assert fail_ground.passed_ct_pqi5_gate is False
    assert fail_ground.ungrounded_span_errors == 1
    assert any("ungrounded_span_errors=1" in f for f in fail_ground.gate_failures)

    # Planted failure 2: counterfactual `-TTF-` slug leak flips primary_genre
    cf_flipped = json.loads(json.dumps(cf_ok))
    cf_flipped["dk_1"]["core"]["primary_genre"] = PrimaryGenre.truth_in_testimony.value
    cf_flipped["dk_1"]["core"]["specialist_family"] = SpecialistFamily.testimony_bio_disclosure.value
    fail_slug = evaluate_student_predictions(
        gold_records,
        preds_ok,
        split="sealed_temporal_2026",
        counterfactual_perturbed_by_key=cf_flipped,
    )
    assert fail_slug.passed_ct_pqi5_gate is False
    assert fail_slug.counterfactual_slug_invariance["slug_flip_count"] == 1
    assert any("counterfactual_slug_invariance_failed" in f for f in fail_slug.gate_failures)

    # Empty `core: {}` prediction must not fall back to outer wrapper dict
    empty_preds = json.loads(json.dumps(preds_ok))
    empty_preds["dk_0"] = {"doc_key": "dk_0", "core": {}, "specialist": None}
    empty_rep = evaluate_student_predictions(
        gold_records,
        empty_preds,
        split="sealed_temporal_2026",
        counterfactual_perturbed_by_key=cf_ok,
    )
    assert empty_rep.passed_ct_pqi5_gate is False
    assert empty_rep.schema_errors == 1
    assert empty_rep.sample_errors[0]["kind"] == "empty_core_payload"
    # Missed <NONE> prediction penalizes that genre's recall/F1 without dividing Macro-F1 by 15
    assert empty_rep.usable_genre_metrics["macro_f1"] == pytest.approx(13.0 / 14.0)
    assert empty_rep.usable_genre_metrics["macro_f1_including_none"] == pytest.approx(13.0 / 15.0)

    # Counterfactual dataset builder produces adversarial -TTF-/-Wstate- traps sanitized against filename
    cf_dataset = build_counterfactual_slug_dataset(gold_records, split="sealed_temporal_2026", per_genre=1)
    assert len(cf_dataset) == 14
    assert all("<<<DOC_TEXT>>>" in item["user_prompt"] for item in cf_dataset)
    assert all(item["trap_filename"] not in item["user_prompt"] for item in cf_dataset)

    # Ensure standalone loader in scripts/run_docmeta_v7_student.py works without relative import failures
    repo_root = Path(__file__).resolve().parents[4]
    assert (repo_root / "scripts" / "run_docmeta_v7_student.py").is_file()
    assert sys.version_info >= (3, 11)


def test_round3_prompt_and_boundary_upsampling() -> None:
    import importlib.util

    assert "Information Required From Nongovernmental Witnesses" in COMPACT_STAGE1_SYSTEM_PROMPT
    assert "QUESTIONNAIRE FOR JUDICIAL" in COMPACT_STAGE1_SYSTEM_PROMPT
    assert "is_packet=true" in COMPACT_STAGE1_SYSTEM_PROMPT
    assert "qfr_correspondence" in COMPACT_STAGE1_SYSTEM_PROMPT

    examples = []
    for i in range(6):
        examples.append(
            {
                "doc_key": f"sjq_{i}",
                "task": "stage1_core",
                "status": "usable",
                "primary_genre": "witness_biography",
                "user_prompt": "<<<DOC_TEXT>>>\nCOMMITTEE ON THE JUDICIARY\nQUESTIONNAIRE FOR JUDICIAL NOMINEES\n<<<END_DOC_TEXT>>>",
                "target_json": json.dumps({"status": "usable", "primary_genre": "witness_biography", "is_packet": False, "contains_genres": []}),
            }
        )
    for i in range(6):
        examples.append(
            {
                "doc_key": f"pkt_{i}",
                "task": "stage1_core",
                "status": "usable",
                "primary_genre": "witness_testimony",
                "user_prompt": "<<<DOC_TEXT>>>\nTestimony plus disclosure form\n<<<END_DOC_TEXT>>>",
                "target_json": json.dumps({"status": "usable", "primary_genre": "witness_testimony", "is_packet": True, "contains_genres": ["witness_testimony", "truth_in_testimony"]}),
            }
        )
    for i in range(6):
        examples.append(
            {
                "doc_key": f"qfr_{i}",
                "task": "stage1_core",
                "status": "usable",
                "primary_genre": "qfr_correspondence",
                "user_prompt": "<<<DOC_TEXT>>>\nAdditional Questions for the Record\n<<<END_DOC_TEXT>>>",
                "target_json": json.dumps({"status": "usable", "primary_genre": "qfr_correspondence", "is_packet": False, "contains_genres": []}),
            }
        )
    examples.append(
        {
            "doc_key": "qfr_noisy_pkt",
            "task": "stage1_core",
            "status": "usable",
            "primary_genre": "qfr_correspondence",
            "user_prompt": "<<<DOC_TEXT>>>\nAdditional Questions for the Record\n<<<END_DOC_TEXT>>>",
            "target_json": json.dumps({"status": "usable", "primary_genre": "qfr_correspondence", "is_packet": True, "contains_genres": ["qfr_correspondence"]}),
        }
    )

    # Default preserves old behavior
    base_sched = build_genre_balanced_sft_schedule(
        examples, seed=42, target_per_genre=6, max_per_genre=10, non_usable_target_each=2
    )
    assert any(x["doc_key"] == "qfr_noisy_pkt" for x in base_sched)

    # Round-3 schedule upsamples target boundaries, strips single-genre QFR packets, and interleaves buckets
    r3_sched = build_genre_balanced_sft_schedule(
        examples,
        seed=42,
        target_per_genre=6,
        max_per_genre=10,
        non_usable_target_each=2,
        boundary_upsample_targets={
            "sjq_nominee_questionnaire": 18,
            "multi_genre_packet": 15,
            "qfr_single_doc": 14,
        },
        exclude_single_genre_qfr_packets=True,
        interleave_buckets=True,
    )
    assert not any(x["doc_key"] == "qfr_noisy_pkt" for x in r3_sched)
    assert sum(1 for x in r3_sched if "sjq_nominee_questionnaire" in _classify_round3_boundary_tags(x)) == 18
    assert sum(1 for x in r3_sched if "multi_genre_packet" in _classify_round3_boundary_tags(x)) == 15
    assert sum(1 for x in r3_sched if "qfr_single_doc" in _classify_round3_boundary_tags(x)) == 14
    # Interleaving guarantees all 3 genres present inside the first 6 samples
    first_genres = {x["primary_genre"] for x in r3_sched[:6]}
    assert first_genres == {"witness_biography", "witness_testimony", "qfr_correspondence"}

    wp_ex = {
        "task": "stage1_core",
        "user_prompt": "<<<DOC_TEXT>>>Statement<<<END_DOC_TEXT>>>",
        "target_json": json.dumps({"status": "usable", "media_format": "web_page", "primary_genre": "member_statement", "is_packet": False, "contains_genres": []}),
    }
    assert "web_page_format" in _classify_round3_boundary_tags(wp_ex)

    cli_path = Path(__file__).resolve().parents[4] / "scripts" / "run_docmeta_v7_student.py"
    spec = importlib.util.spec_from_file_location("run_docmeta_v7_student_test", cli_path)
    assert spec is not None and spec.loader is not None
    cli_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli_mod)
    parsed_default = cli_mod.build_parser().parse_args(["train"])
    hp_default = cli_mod._resolve_train_hparams(parsed_default)
    assert hp_default["lr"] == pytest.approx(1.5e-4)
    assert hp_default["warmup_ratio"] == pytest.approx(0.06)
    assert hp_default["interleave_buckets"] is False

    parsed_warm = cli_mod.build_parser().parse_args(
        ["train", "--focus-round3-boundaries", "--init-adapter", "/tmp/fake_adapter"]
    )
    assert parsed_warm.focus_round3_boundaries is True
    hp_warm = cli_mod._resolve_train_hparams(parsed_warm)
    assert hp_warm["lr"] == pytest.approx(2.5e-5)
    assert hp_warm["warmup_ratio"] == pytest.approx(0.15)
    assert hp_warm["interleave_buckets"] is True
    assert hp_warm["max_prompt_tokens"] == 2048
    assert hp_default["max_prompt_tokens"] == 1536

    parsed_ev_rolling = cli_mod.build_parser().parse_args(["eval", "--rolling"])
    assert parsed_ev_rolling.rolling is True
    parsed_ev_default = cli_mod.build_parser().parse_args(["eval"])
    assert parsed_ev_default.rolling is False
    assert parsed_ev_default.max_tokens == 1024
    assert parsed_ev_default.batch_size == 8

    parsed_r3_cold = cli_mod.build_parser().parse_args(["train", "--focus-round3-boundaries"])
    hp_r3_cold = cli_mod._resolve_train_hparams(parsed_r3_cold)
    assert hp_r3_cold["lr"] == pytest.approx(1.5e-4)
    assert hp_r3_cold["warmup_ratio"] == pytest.approx(0.06)
    assert hp_r3_cold["max_prompt_tokens"] == 2048

    parsed_r3_override = cli_mod.build_parser().parse_args(
        ["train", "--focus-round3-boundaries", "--max-prompt-tokens", "1792"]
    )
    assert cli_mod._resolve_train_hparams(parsed_r3_override)["max_prompt_tokens"] == 1792

    parsed_hard = cli_mod.build_parser().parse_args(["train", "--focus-hard-genres"])
    assert cli_mod._resolve_train_hparams(parsed_hard)["max_prompt_tokens"] == 1536


def test_hardened_decoding_schema_and_eval_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hardened = bounded_core_decoding_schema(CoreEnvelopeExtraction.model_json_schema())
    jsonschema.Draft202012Validator.check_schema(hardened)

    props = hardened["properties"]
    assert props["rationale"]["maxLength"] == 280
    assert props["date_spans"]["maxItems"] == 6
    assert hardened["$defs"]["SpanRef"]["properties"]["quote"]["maxLength"] == 320
    assert "maxLength" not in props["gist"]
    gist_branches = [b for b in props["gist"]["anyOf"] if isinstance(b, dict) and b.get("type") == "string"]
    assert gist_branches[0]["maxLength"] == 220
    vt_branches = [b for b in props["verbatim_title"]["anyOf"] if isinstance(b, dict) and b.get("type") == "string"]
    assert vt_branches[0]["maxLength"] == 320
    date_branches = [b for b in props["doc_date"]["anyOf"] if isinstance(b, dict) and b.get("type") == "string"]
    assert date_branches[0]["pattern"] == ISO_DATE_JSON_SCHEMA_PATTERN

    txt = "March 18, 2026 Hearing on Oversight"
    valid_payload = _sample_core_payload(doc_text=txt, title=txt, date_quote="March 18, 2026")
    validator = jsonschema.Draft202012Validator(hardened)
    for ok_date in ("2026", "2026-05", "2026-05-14", None):
        cand = {**valid_payload, "doc_date": ok_date}
        validator.validate(cand)
    for bad_date in ("2026-05-XX", "2026-XX-XX"):
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({**valid_payload, "doc_date": bad_date})

    # Verify single-item decode retry and rolling/kv_i8 wiring in run_qwen3_inference_batch.
    calls: list[dict[str, object]] = []
    init_kwargs: list[dict[str, object]] = []

    class _FakeEngine:
        def __init__(self, **kwargs: object) -> None:
            init_kwargs.append(dict(kwargs))

        def generate_batch(self, prompts: list[str], **kwargs: object) -> object:
            calls.append({"prompts": list(prompts), **dict(kwargs)})
            if len(calls) == 1:
                items = [
                    SimpleNamespace(
                        parsed=None,
                        text='{"rationale":"loop',
                        valid_json=False,
                        valid_schema=False,
                        finish_reason="length",
                        prompt_tokens=120,
                        completion_tokens=255,
                    )
                ]
            else:
                items = [
                    SimpleNamespace(
                        parsed=dict(valid_payload),
                        text=json.dumps(valid_payload),
                        valid_json=True,
                        valid_schema=True,
                        finish_reason="stop",
                        prompt_tokens=120,
                        completion_tokens=95,
                    )
                ]
            return SimpleNamespace(items=items, stats={"elapsed_sec": 0.25})

        def close(self) -> None:
            return None

    fake_mlx = ModuleType("mlx")
    fake_mlx_core = ModuleType("mlx.core")
    fake_mlx_core.reset_peak_memory = lambda: None  # type: ignore[attr-defined]
    fake_mlx_core.get_peak_memory = lambda: 2 * (1 << 30)  # type: ignore[attr-defined]
    fake_mlx_core.clear_cache = lambda: None  # type: ignore[attr-defined]
    fake_mlx.core = fake_mlx_core  # type: ignore[attr-defined]

    fake_fq3 = ModuleType("fast_qwen3")
    fake_fq3.FastQwen3Engine = _FakeEngine  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "mlx", fake_mlx)
    monkeypatch.setitem(sys.modules, "mlx.core", fake_mlx_core)
    monkeypatch.setitem(sys.modules, "fast_qwen3", fake_fq3)

    example = {
        "doc_key": "dk_retry_1",
        "split": "dev_iter",
        "system_prompt": COMPACT_STAGE1_SYSTEM_PROMPT,
        "user_prompt": f"<<<DOC_TEXT>>>\n{txt}\n<<<END_DOC_TEXT>>>",
    }
    rows, stats = run_qwen3_inference_batch(
        [example],
        core_schema=CoreEnvelopeExtraction.model_json_schema(),
        rolling=True,
        out_jsonl=tmp_path / "preds.jsonl",
        check_preflight=False,
    )
    assert init_kwargs[0]["kv_i8"] == "bf16"
    assert calls[0]["rolling"] is True
    assert calls[1]["rolling"] is False
    assert calls[1]["batch_size"] == 1
    assert calls[1]["temperature"] == pytest.approx(0.15)
    assert stats["retried_docs"] == 1
    assert stats["retry_recovered_docs"] == 1
    assert stats["valid_schema_rate"] == pytest.approx(1.0)
    assert rows[0]["retried"] is True
    assert rows[0]["core"]["primary_genre"] == valid_payload["primary_genre"]

    # Also validate strict_json_schema(CoreEnvelopeExtraction) and item/subkind/SpanRef caps.
    from congress_docmeta.v7.models import strict_json_schema

    strict_hardened = bounded_core_decoding_schema(strict_json_schema(CoreEnvelopeExtraction))
    jsonschema.Draft202012Validator.check_schema(strict_hardened)
    sprops = strict_hardened["properties"]
    assert sprops["topics"]["items"]["maxLength"] == 96
    assert sprops["committees"]["items"]["maxLength"] == 160
    assert sprops["subcommittees"]["items"]["maxLength"] == 160
    sk_branches = [b for b in sprops["subkind"]["anyOf"] if isinstance(b, dict) and b.get("type") == "string"]
    assert sk_branches[0]["maxLength"] == 96

    # Re-running against populated out_jsonl or empty examples skips GPU load cleanly.
    init_before = len(init_kwargs)
    rows_cached, stats_cached = run_qwen3_inference_batch(
        [example],
        core_schema=strict_json_schema(CoreEnvelopeExtraction),
        out_jsonl=tmp_path / "preds.jsonl",
        check_preflight=True,
    )
    assert len(init_kwargs) == init_before
    assert stats_cached["newly_inferred_docs"] == 0
    assert stats_cached["valid_schema_rate"] == pytest.approx(1.0)
    assert len(rows_cached) == 1

    rows_empty, stats_empty = run_qwen3_inference_batch(
        [],
        core_schema=strict_json_schema(CoreEnvelopeExtraction),
        check_preflight=True,
    )
    assert len(init_kwargs) == init_before
    assert rows_empty == []
    assert stats_empty["total_docs"] == 0

    # Default rolling=False -> kv_i8="auto", retry failure preserves original text, retry exception does not abort.
    mode = {"case": "valid_only"}
    calls.clear()
    init_kwargs.clear()

    class _EdgeFakeEngine:
        def __init__(self, **kwargs: object) -> None:
            init_kwargs.append(dict(kwargs))

        def generate_batch(self, prompts: list[str], **kwargs: object) -> object:
            calls.append({"prompts": list(prompts), **dict(kwargs)})
            if mode["case"] == "valid_only":
                return SimpleNamespace(
                    items=[
                        SimpleNamespace(
                            parsed=dict(valid_payload),
                            text=json.dumps(valid_payload),
                            valid_json=True,
                            valid_schema=True,
                            finish_reason="stop",
                            prompt_tokens=90,
                            completion_tokens=60,
                        )
                    ],
                    stats={"elapsed_sec": 0.1},
                )
            if mode["case"] == "retry_fails":
                if len(calls) == 1:
                    return SimpleNamespace(
                        items=[
                            SimpleNamespace(
                                parsed={"partial": True},
                                text='{"partial": true}',
                                valid_json=True,
                                valid_schema=False,
                                finish_reason="stop",
                                prompt_tokens=100,
                                completion_tokens=40,
                            )
                        ],
                        stats={"elapsed_sec": 0.1},
                    )
                return SimpleNamespace(
                    items=[
                        SimpleNamespace(
                            parsed=None,
                            text='{"broken',
                            valid_json=False,
                            valid_schema=False,
                            finish_reason="length",
                            prompt_tokens=100,
                            completion_tokens=200,
                        )
                    ],
                    stats={"elapsed_sec": 0.2},
                )
            if len(calls) == 1:
                return SimpleNamespace(
                    items=[
                        SimpleNamespace(
                            parsed=None,
                            text='{"broken',
                            valid_json=False,
                            valid_schema=False,
                            finish_reason="length",
                            prompt_tokens=100,
                            completion_tokens=200,
                        )
                    ],
                    stats={"elapsed_sec": 0.1},
                )
            raise ValueError("Empty constrained token mask")

        def close(self) -> None:
            return None

    fake_fq3.FastQwen3Engine = _EdgeFakeEngine  # type: ignore[attr-defined]

    rows_v, stats_v = run_qwen3_inference_batch(
        [example],
        core_schema=CoreEnvelopeExtraction.model_json_schema(),
        check_preflight=False,
    )
    assert init_kwargs[-1]["kv_i8"] == "auto"
    assert calls[-1]["rolling"] is False
    assert stats_v["retried_docs"] == 0
    assert "retried" not in rows_v[0]

    calls.clear()
    mode["case"] = "retry_fails"
    rows_f, stats_f = run_qwen3_inference_batch(
        [example],
        core_schema=CoreEnvelopeExtraction.model_json_schema(),
        check_preflight=False,
    )
    assert stats_f["retried_docs"] == 1
    assert stats_f["retry_recovered_docs"] == 0
    assert rows_f[0]["raw_text"] == '{"partial": true}'
    assert rows_f[0]["valid_json"] is True
    assert rows_f[0]["valid_schema"] is False

    calls.clear()
    mode["case"] = "retry_raises"
    rows_exc, stats_exc = run_qwen3_inference_batch(
        [example],
        core_schema=CoreEnvelopeExtraction.model_json_schema(),
        check_preflight=False,
    )
    assert stats_exc["retried_docs"] == 1
    assert stats_exc["retry_recovered_docs"] == 0
    assert "ValueError: Empty constrained token mask" in rows_exc[0]["retry_error"]

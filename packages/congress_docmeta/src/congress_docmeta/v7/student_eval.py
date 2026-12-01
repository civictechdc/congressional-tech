"""Purely programmatic `sealed_temporal_2026` qualification & counterfactual slug-invariance evaluator (`ct-pqi5`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .factory.grounding import (
    extract_triage_tuple,
    repair_span_refs_in_payload,
    verify_span_grounding,
)
from .factory.splits import compute_agreement_metrics
from .models import (
    CoreEnvelopeExtraction,
    DocStatus,
    PrimaryGenre,
    SPECIALIST_MODELS,
    SpecialistFamily,
    verify_grounded_extraction,
)
from .release_contract import format_two_channel_input


def _all_doc_label(status: str | None, primary_genre: str | None) -> str:
    if status == DocStatus.usable.value and primary_genre:
        return str(primary_genre)
    return f"status:{status or 'missing'}"


def check_forbidden_context_guardrails() -> tuple[bool, list[str]]:
    """Verify `format_two_channel_input` strictly rejects `filename` and `congress_gov_role`."""
    failures: list[str] = []
    for key, val in (
        ("filename", "HHRG-119-GO00-TTF-Trap-20260401.pdf"),
        ("congress_gov_role", "Truth in Testimony"),
    ):
        try:
            format_two_channel_input("Test document text.", context={key: val})
        except ValueError:
            continue
        failures.append(f"format_two_channel_input failed to reject forbidden key {key!r}")
    return len(failures) == 0, failures


def evaluate_counterfactual_slug_invariance(
    baseline_by_key: Mapping[str, Mapping[str, Any]],
    perturbed_by_key: Mapping[str, Mapping[str, Any]],
    cleaned_text_by_key: Mapping[str, str],
    *,
    repair_spans: bool = True,
) -> dict[str, Any]:
    """Verify misleading `-TTF-`/`-Wstate-` slug perturbations cause zero triage flips or ungrounded spans."""
    guard_ok, guard_failures = check_forbidden_context_guardrails()
    checked = 0
    flips: list[dict[str, Any]] = []
    perturbed_ungrounded: list[dict[str, Any]] = []

    for dk, pert_pred in perturbed_by_key.items():
        if dk not in baseline_by_key:
            continue
        checked += 1
        base_core = dict(baseline_by_key[dk].get("core") or baseline_by_key[dk])
        pert_core = dict(pert_pred.get("core") or pert_pred)
        txt = cleaned_text_by_key.get(dk, "")
        if repair_spans and txt:
            pert_core = repair_span_refs_in_payload(txt, pert_core)

        base_tuple = extract_triage_tuple(base_core)
        pert_tuple = extract_triage_tuple(pert_core)
        if base_tuple != pert_tuple:
            flips.append({"doc_key": dk, "baseline": base_tuple, "perturbed": pert_tuple})

        if txt:
            g_res = verify_span_grounding(txt, pert_core, allow_whitespace_norm=True)
            if not g_res.passed:
                perturbed_ungrounded.append(
                    {"doc_key": dk, "errors": [e.reason for e in g_res.errors]}
                )

    passed = (
        guard_ok
        and checked > 0
        and len(flips) == 0
        and len(perturbed_ungrounded) == 0
    )
    return {
        "passed": passed,
        "forbidden_context_guard_ok": guard_ok,
        "guard_failures": guard_failures,
        "checked_pairs": checked,
        "slug_flip_count": len(flips),
        "invariance_rate": round((checked - len(flips)) / checked, 4) if checked else 0.0,
        "perturbed_ungrounded_count": len(perturbed_ungrounded),
        "flips": flips[:25],
        "perturbed_ungrounded": perturbed_ungrounded[:25],
    }


@dataclass
class StudentEvaluationReport:
    split: str
    total_docs: int
    predicted_docs: int
    missing_predictions: int
    schema_errors: int
    ungrounded_span_errors: int
    usable_genre_metrics: dict[str, Any]
    all_docs_label_metrics: dict[str, Any]
    status_metrics: dict[str, Any]
    media_format_metrics: dict[str, Any]
    is_packet_metrics: dict[str, Any]
    exact_4tuple_accuracy: float
    counterfactual_slug_invariance: dict[str, Any]
    throughput: dict[str, Any]
    passed_ct_pqi5_gate: bool
    grounding_diagnostics: dict[str, Any] = field(default_factory=dict)
    gate_failures: list[str] = field(default_factory=list)
    sample_errors: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "split": self.split,
            "total_docs": self.total_docs,
            "predicted_docs": self.predicted_docs,
            "missing_predictions": self.missing_predictions,
            "schema_errors": self.schema_errors,
            "ungrounded_span_errors": self.ungrounded_span_errors,
            "grounding_diagnostics": self.grounding_diagnostics,
            "usable_genre_metrics": self.usable_genre_metrics,
            "all_docs_label_metrics": self.all_docs_label_metrics,
            "status_metrics": self.status_metrics,
            "media_format_metrics": self.media_format_metrics,
            "is_packet_metrics": self.is_packet_metrics,
            "exact_4tuple_accuracy": round(self.exact_4tuple_accuracy, 4),
            "counterfactual_slug_invariance": self.counterfactual_slug_invariance,
            "throughput": self.throughput,
            "passed_ct_pqi5_gate": self.passed_ct_pqi5_gate,
            "gate_failures": list(self.gate_failures),
            "sample_errors": list(self.sample_errors),
        }


def evaluate_student_predictions(
    gold_records: Sequence[Mapping[str, Any]],
    predictions_by_key: Mapping[str, Mapping[str, Any]],
    *,
    split: str = "sealed_temporal_2026",
    counterfactual_perturbed_by_key: Mapping[str, Mapping[str, Any]] | None = None,
    repair_spans: bool = True,
    total_wall_sec: float | None = None,
    peak_mem_gb: float | None = None,
    min_macro_f1: float = 0.90,
    min_gwet_ac1: float = 0.90,
) -> StudentEvaluationReport:
    """Score student predictions against `gold_records` purely programmatically (zero LLM judge)."""
    target_gold = [r for r in gold_records if not split or str(r.get("split")) == split]
    if not target_gold:
        raise ValueError(f"No gold records found for split={split!r}")

    usable_true: list[str] = []
    usable_pred: list[str] = []
    all_true: list[str] = []
    all_pred: list[str] = []
    status_true: list[str] = []
    status_pred: list[str] = []
    media_true: list[str] = []
    media_pred: list[str] = []
    packet_true: list[str] = []
    packet_pred: list[str] = []

    exact_4tuple_hits = 0
    missing_preds = 0
    schema_errors = 0
    ungrounded_errors = 0
    sample_errors: list[dict[str, Any]] = []
    cleaned_text_by_key: dict[str, str] = {}
    repaired_preds_by_key: dict[str, dict[str, Any]] = {}

    tot_tokens = 0
    tot_elapsed = 0.0
    raw_ungrounded_docs = 0
    raw_ungrounded_field_counts: dict[str, int] = {}
    gold_title_span_docs = 0
    pred_grounded_title_span_on_gold = 0
    gold_doc_date_docs = 0
    pred_grounded_date_span_on_gold = 0
    doc_date_exact_hits = 0

    for rec in target_gold:
        dk = str(rec["doc_key"])
        cleaned_text = str(rec.get("cleaned_text") or "")
        cleaned_text_by_key[dk] = cleaned_text

        g_core = dict(rec.get("core_gold") or {})
        g_status = str(g_core.get("status") or rec.get("status"))
        g_genre = g_core.get("primary_genre") if "primary_genre" in g_core else rec.get("primary_genre")
        g_media = g_core.get("media_format") if "media_format" in g_core else rec.get("media_format")
        g_packet = bool(g_core.get("is_packet", rec.get("is_packet", False)))

        pred_entry = predictions_by_key.get(dk)
        if pred_entry is None:
            missing_preds += 1
            schema_errors += 1
            p_core: dict[str, Any] = {}
            p_spec: dict[str, Any] | None = None
        else:
            raw_core = pred_entry["core"] if "core" in pred_entry else pred_entry
            p_core = dict(raw_core) if isinstance(raw_core, Mapping) else {}
            p_spec = dict(pred_entry["specialist"]) if pred_entry.get("specialist") is not None else None
            raw_uf = [str(f) for f in (pred_entry.get("raw_ungrounded_fields") or []) if f]
            if raw_uf:
                raw_ungrounded_docs += 1
                for fld in raw_uf:
                    base_fld = fld.split("[", 1)[0]
                    raw_ungrounded_field_counts[base_fld] = raw_ungrounded_field_counts.get(base_fld, 0) + 1
            if pred_entry.get("completion_tokens") is not None:
                tot_tokens += int(pred_entry["completion_tokens"])
            if pred_entry.get("elapsed_sec") is not None:
                tot_elapsed += float(pred_entry["elapsed_sec"])

        if repair_spans and p_core and cleaned_text:
            p_core = repair_span_refs_in_payload(cleaned_text, p_core)
        if repair_spans and p_spec and cleaned_text:
            p_spec = repair_span_refs_in_payload(cleaned_text, p_spec)

        repaired_preds_by_key[dk] = {"core": p_core, "specialist": p_spec}

        # Validate Pydantic schemas and verbatim span grounding.
        core_model: CoreEnvelopeExtraction | None = None
        spec_model: Any = None
        if p_core:
            try:
                core_model = CoreEnvelopeExtraction.model_validate(p_core)
            except Exception as exc:
                schema_errors += 1
                if len(sample_errors) < 25:
                    sample_errors.append({"doc_key": dk, "kind": "schema_error", "error": str(exc)})

            if core_model is not None and p_spec is not None and core_model.specialist_family is not None:
                try:
                    spec_cls = SPECIALIST_MODELS[SpecialistFamily(core_model.specialist_family)]
                    spec_model = spec_cls.model_validate(p_spec)
                except Exception as exc:
                    schema_errors += 1
                    if len(sample_errors) < 25:
                        sample_errors.append({"doc_key": dk, "kind": "specialist_schema_error", "error": str(exc)})

            # Grounding checks on cleaned_text.
            row_ground_errs: list[str] = []
            if core_model is not None:
                row_ground_errs.extend(
                    verify_grounded_extraction(core_model, spec_model, cleaned_text, normalize_ws=True)
                )
            g_res = verify_span_grounding(cleaned_text, p_core, allow_whitespace_norm=True)
            if not g_res.passed:
                for gv in g_res.errors:
                    row_ground_errs.append(f"{gv.field_path}: {gv.reason}")
            if p_spec is not None:
                sg_res = verify_span_grounding(cleaned_text, p_spec, allow_whitespace_norm=True)
                if not sg_res.passed:
                    for gv in sg_res.errors:
                        row_ground_errs.append(f"specialist.{gv.field_path}: {gv.reason}")

            if row_ground_errs:
                ungrounded_errors += 1
                if len(sample_errors) < 25:
                    sample_errors.append(
                        {"doc_key": dk, "kind": "ungrounded_span", "errors": row_ground_errs[:5]}
                    )
        elif pred_entry is not None:
            row_ground_errs = []
            schema_errors += 1
            if len(sample_errors) < 25:
                sample_errors.append({"doc_key": dk, "kind": "empty_core_payload", "error": "Empty or unparsed core payload."})
        else:
            row_ground_errs = []

        if g_core.get("title_span") is not None:
            gold_title_span_docs += 1
            title_ground_bad = any("title_span" in err or "verbatim_title" in err for err in row_ground_errs)
            if p_core.get("title_span") is not None and not title_ground_bad:
                pred_grounded_title_span_on_gold += 1

        if g_core.get("doc_date") is not None:
            gold_doc_date_docs += 1
            date_ground_bad = any("date_spans" in err for err in row_ground_errs)
            if bool(p_core.get("date_spans")) and not date_ground_bad:
                pred_grounded_date_span_on_gold += 1
                if p_core.get("doc_date") == g_core.get("doc_date"):
                    doc_date_exact_hits += 1

        p_status = str(p_core.get("status")) if p_core.get("status") is not None else "<MISSING>"
        p_genre = p_core.get("primary_genre")
        p_media = p_core.get("media_format")
        p_packet = bool(p_core.get("is_packet", False)) if p_core else False

        status_true.append(g_status)
        status_pred.append(p_status)
        all_true.append(_all_doc_label(g_status, g_genre))
        all_pred.append(_all_doc_label(p_status, p_genre))
        packet_true.append(str(g_packet))
        packet_pred.append(str(p_packet))

        if g_status == DocStatus.usable.value and g_genre:
            usable_true.append(str(g_genre))
            usable_pred.append(str(p_genre) if (p_status == DocStatus.usable.value and p_genre) else "<NONE>")
            media_true.append(str(g_media))
            media_pred.append(str(p_media) if p_media is not None else "<NONE>")

        g_tuple = (g_status, str(g_media) if g_media is not None else None, g_packet, str(g_genre) if g_genre else None)
        p_tuple = (
            p_status if p_status != "<MISSING>" else None,
            str(p_media) if (p_status == DocStatus.usable.value and p_media is not None) else None,
            p_packet,
            str(p_genre) if (p_status == DocStatus.usable.value and p_genre) else None,
        )
        if g_tuple == p_tuple:
            exact_4tuple_hits += 1

    genre_order = [g.value for g in PrimaryGenre]
    usable_metrics = compute_agreement_metrics(usable_true, usable_pred, labels=genre_order)
    usable_metrics["macro_f1_including_none"] = usable_metrics["macro_f1"]
    usable_metrics["macro_f1"] = sum(usable_metrics["per_class"][g]["f1"] for g in genre_order) / len(genre_order)
    all_docs_metrics = compute_agreement_metrics(all_true, all_pred)
    status_metrics = compute_agreement_metrics(status_true, status_pred)
    media_metrics = compute_agreement_metrics(media_true, media_pred)
    packet_metrics = compute_agreement_metrics(packet_true, packet_pred)
    exact_4tuple_acc = exact_4tuple_hits / len(target_gold)

    if counterfactual_perturbed_by_key is not None:
        cf_report = evaluate_counterfactual_slug_invariance(
            repaired_preds_by_key,
            counterfactual_perturbed_by_key,
            cleaned_text_by_key,
            repair_spans=repair_spans,
        )
    else:
        guard_ok, guard_failures = check_forbidden_context_guardrails()
        cf_report = {
            "passed": False,
            "forbidden_context_guard_ok": guard_ok,
            "guard_failures": guard_failures,
            "checked_pairs": 0,
            "slug_flip_count": 0,
            "invariance_rate": 0.0,
            "perturbed_ungrounded_count": 0,
            "note": "No counterfactual perturbed predictions supplied.",
        }

    eff_wall = float(total_wall_sec) if total_wall_sec is not None else tot_elapsed
    throughput = {
        "wall_sec": round(eff_wall, 3),
        "docs_per_sec": round(len(target_gold) / eff_wall, 3) if eff_wall > 0 else None,
        "completion_tokens": tot_tokens,
        "decode_tok_s": round(tot_tokens / eff_wall, 2) if (eff_wall > 0 and tot_tokens > 0) else None,
        "peak_mem_gb": round(float(peak_mem_gb), 3) if peak_mem_gb is not None else None,
    }

    gate_failures: list[str] = []
    if missing_preds > 0:
        gate_failures.append(f"missing_predictions={missing_preds}")
    if schema_errors > 0:
        gate_failures.append(f"schema_errors={schema_errors}")
    if ungrounded_errors > 0:
        gate_failures.append(f"ungrounded_span_errors={ungrounded_errors}")
    if usable_metrics["macro_f1"] < min_macro_f1:
        gate_failures.append(f"usable_macro_f1={usable_metrics['macro_f1']:.4f} < {min_macro_f1:.2f}")
    if usable_metrics["gwet_ac1"] < min_gwet_ac1:
        gate_failures.append(f"usable_gwet_ac1={usable_metrics['gwet_ac1']:.4f} < {min_gwet_ac1:.2f}")
    if all_docs_metrics["gwet_ac1"] < min_gwet_ac1:
        gate_failures.append(f"all_docs_gwet_ac1={all_docs_metrics['gwet_ac1']:.4f} < {min_gwet_ac1:.2f}")
    if not cf_report["passed"]:
        gate_failures.append(f"counterfactual_slug_invariance_failed(flips={cf_report.get('slug_flip_count')}, checked={cf_report.get('checked_pairs')})")

    predicted_docs = len(target_gold) - missing_preds
    grounding_diagnostics = {
        "raw_model_ungrounded_docs": raw_ungrounded_docs,
        "raw_model_ungrounded_rate": round(raw_ungrounded_docs / predicted_docs, 4) if predicted_docs > 0 else 0.0,
        "raw_ungrounded_field_counts": dict(sorted(raw_ungrounded_field_counts.items())),
        "post_verified_ungrounded_docs": ungrounded_errors,
        "gold_title_span_docs": gold_title_span_docs,
        "pred_grounded_title_span_on_gold": pred_grounded_title_span_on_gold,
        "title_span_recall": round(pred_grounded_title_span_on_gold / gold_title_span_docs, 4)
        if gold_title_span_docs > 0
        else 1.0,
        "gold_doc_date_docs": gold_doc_date_docs,
        "pred_grounded_date_span_on_gold": pred_grounded_date_span_on_gold,
        "date_span_recall": round(pred_grounded_date_span_on_gold / gold_doc_date_docs, 4)
        if gold_doc_date_docs > 0
        else 1.0,
        "doc_date_exact_match_rate": round(doc_date_exact_hits / gold_doc_date_docs, 4)
        if gold_doc_date_docs > 0
        else 1.0,
    }

    return StudentEvaluationReport(
        split=split,
        total_docs=len(target_gold),
        predicted_docs=predicted_docs,
        missing_predictions=missing_preds,
        schema_errors=schema_errors,
        ungrounded_span_errors=ungrounded_errors,
        grounding_diagnostics=grounding_diagnostics,
        usable_genre_metrics=usable_metrics,
        all_docs_label_metrics=all_docs_metrics,
        status_metrics=status_metrics,
        media_format_metrics=media_metrics,
        is_packet_metrics=packet_metrics,
        exact_4tuple_accuracy=exact_4tuple_acc,
        counterfactual_slug_invariance=cf_report,
        throughput=throughput,
        passed_ct_pqi5_gate=len(gate_failures) == 0,
        gate_failures=gate_failures,
        sample_errors=sample_errors,
    )


__all__ = [
    "StudentEvaluationReport",
    "check_forbidden_context_guardrails",
    "evaluate_counterfactual_slug_invariance",
    "evaluate_student_predictions",
]

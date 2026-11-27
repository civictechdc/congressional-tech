# Owner Decision A4: Local Apple Silicon Student Architecture (`ct-pqi5` / DocMeta V7.3b)

**Status:** Selected & Implemented (`Qwen3.5-4B-OptiQ-4bit` single-stage SFT student + Stage-0 `preextract`, pending final `sealed_temporal_2026` gate receipt below)  
**Ticket:** [`ct-pqi5`](../../.tickets/ct-pqi5.md)  
**Contract:** [`docs/plans/docmeta-v7-release-contract.md`](../plans/docmeta-v7-release-contract.md)  
**Hardware / Runtime:** Local Apple Silicon (`M4 Pro`, `48 GB` unified memory, MLX `0.32.4` via `/Users/mikewolfd/Work/fast-silicon/.venv/bin/python`)

## Decision

Adopt **Option C**: deterministic **Stage-0 `congress_docmeta.v7.preextract`** (`detect_non_usable_status`, `extract_deterministic_signals`, `build_v7_text_window` + `ct-o7ew` `rescued_p15` OCR overlay, `p12_clean_plus_p3_bidi_clean_9000`) paired with a single local **`Qwen3.5-4B-OptiQ-4bit`** MLX student (`fast-qwen3`) trained with **`R2` Hybrid `GatedDeltaNet` + Attention LoRA** (`rank=16`, `lora_alpha=32`, freezing `in_proj_a`, `in_proj_b`, `conv1d`, `A_log`, `dt_bias`), **`enable_thinking=False`**, and **`llguidance` strict JSON Schema decoding**.

We explicitly reject:
- **Option A (2-tier `Laya-421M` encoder + ~4B MLX cascade)** for DocMeta V7.3b triage + grounded extraction; and
- **Option B (`gemma-4-E2B-it-qat-4bit` MLX student)** as the primary trainable student.

## Evidence & Technical Grounding

1. **Why a 2-tier encoder (`Laya-421M` / `bge-small`) does not solve DocMeta V7:**
   - **Context window truncation:** Dense classification encoders (`bge-small-en-v1.5`, `Laya-421M` `512–640` token cap) truncate roughly **75%+** of the unified `9,000`-character `p12_clean_plus_p3_bidi_clean_9000` window (`p50=1,163` prompt tokens, `p90=2,286` tokens, `max=4,746` tokens measured on `sft_train`), clipping `[... p3 rescue ...]` and `[... page N tail ...]` where vote roll calls, signature blocks, and witness disclosures often reside.
   - **Zero extraction capability:** Classification/pointer encoders cannot emit verbatim `SpanRef` (`title_span`, `date_spans`), `verbatim_title`, normalized ISO `doc_date`, `committees`, `gist`, `topics`, or Stage-2 specialist fields (`EventLogistics`, `PersonaEntry`, etc.). Because `98.68%` (`10,349 / 10,487`) of `docmeta_v7_3.parquet` is `usable` and `preextract.detect_non_usable_status` already catches deterministic stubs at `0` GPU cost, an encoder pre-gate adds cold-start RAM and latency without reducing `4B` calls on usable documents.

2. **Why `Qwen3.5-4B-OptiQ-4bit` beats `gemma-4-E2B-it-qat-4bit` on this Mac:**
   - **Trainability & `fast-silicon` autograd support:** `FastGemma4Model` in `/Users/mikewolfd/Work/fast-silicon/packages/fast-gemma4/` is inference-only (not an `nn.Module` autograd graph; `fast-gemma4/scripts/train_lora.py` imports `mlx_lm`, which is not installed offline in `fast-silicon/.venv`). By contrast, `FastQwen3Model` (`fast-qwen3`) supports end-to-end `mx.value_and_grad` over `R2` LoRA tensors (`apply_lora_tensors`, `safe_training_sdpa`, `forward_hidden`, `project_logits(full_vocab=True)`), plus safe offline 8-bit promotion (`merge_lora_weights_safe(..., promote_4bit_to_8bit=True)`) or zero-loss hot-swappable adapter serving (`lora_adapter=...`).
   - **Gemma-4 `<|channel>thought` spontaneous leakage & bounded-thinking findings (`fast-silicon/docs/BENCHMARKS.md`):**
     - Even with `enable_thinking=False`, `Gemma-4 IT` spontaneously emits `<|channel>thought\n...<channel|>` reasoning prefixes (`32 / 76` MMLU items observed in `fast-silicon`), forcing pre-decode token-ID channel stripping before JSON schema validation; `llguidance` grammar constraining on raw token IDs fails unless the grammar/stripper explicitly accommodates unrequested `<|channel>thought` spans.
     - Conversely, **bounded thinking `< 384` tokens** (`fast-silicon/docs/BENCHMARKS.md` "Gemma-4 Bounded Thinking Discovery") degrades accuracy (`-16 pp` to `-31 pp` accuracy valley when forced closed mid-CoT), whereas **two-channel SFT with `enable_thinking=False` and `rationale` as the first JSON schema property (`<= 280` chars)** gives structured chain-of-thought reasoning inside the validated schema at low token latency (`p50=352` completion tokens) with zero `<|channel>` leakage.
   - **Structured JSON baseline capability (`fast-silicon/docs/BENCHMARKS.md`):** `Qwen3.5-4B-OptiQ-4bit` already holds stronger zero-shot structured schema extraction scores (`Cat-4 0.9024`, `LiquidAI F1 0.9248`) than `gemma-4-E2B-it` (`Cat-4 0.8836`), and compiles clean `llguidance` `GrammarHelper` matchers across `CoreEnvelopeExtraction` and all 5 `SPECIALIST_MODELS` schemas.

## Pipeline Architecture Implemented

1. **Unified Input & OCR Overlay (`congress_docmeta.v7.student_data`):**
   - Joins `docmeta_v7_3.parquet` (`10,487` gold rows) with exact `text_window_sha256`-verified windows and `ct-o7ew` `rescued_p15.parquet` (`559` rescued PDFs, `23` overlapping V7.3a.1).
   - Strips invisible Unicode bidi/format characters and re-anchors legacy spans via `release_contract.reanchor_payload_for_clean_text(..., normalize_ws=True)` (`151` rows repaired cleanly, `0 / 10,487` remaining Pydantic or span-grounding errors).
   - Formats prompts strictly via `release_contract.format_two_channel_input` (`<<<DOCUMENT_CONTEXT>>>` + sovereign `<<<DOC_TEXT>>>`, `STUDENT_CONTEXT_DROPOUT_RATE = 0.50` on `train`, rejecting forbidden `filename` and `congress_gov_role` keys).
2. **Balanced `R2` LoRA SFT & Batched Inference (`congress_docmeta.v7.student_train`, `scripts/run_docmeta_v7_student.py`):**
   - Class-balanced SFT sampling upsamples rare genres (`oversight_or_committee_letter`: `69`, `budget_or_cost_estimate`: `130`, `truth_in_testimony`: `142`, non-usable statuses) alongside `witness_testimony` (`1,150`) and `hearing_transcript` (`840`).
   - Trains `R2` Hybrid GDN + Attention + MLP LoRA adapters (`rank=16`, `lora_alpha=32`, freezing `in_proj_a`, `in_proj_b`, `conv1d`, `A_log`, `dt_bias`) with answer-only chunked cross-entropy (`mx.stop_gradient` below `lora_start_layer`).
   - Decodes via `FastQwen3Engine(kv_i8="auto", default_enable_thinking=False)` with `llguidance` `json_schema=strict_json_schema(CoreEnvelopeExtraction)`.
3. **Purely Programmatic Qualification (`congress_docmeta.v7.student_eval`):**
   - Zero LLM judge: scores `Macro-F1`, `Gwet AC1`, `Cohen kappa`, `4-tuple` accuracy, Pydantic schema errors, verbatim `SpanRef` grounding (`0` errors required after `repair_span_refs_in_payload`), forbidden-context guardrails, and counterfactual `-TTF-`/`-Wstate-` slug invariance across stratified `sealed_temporal_2026` traps.

## Empirical Measurements (`ct-pqi5`)

### Corpus Preparation (`docmeta_v7_3.parquet` + `rescued_p15.parquet`)
- Prepared `10,487` gold records (`train=6,962`, `dev_iter=1,228`, `sealed_temporal_2026=2,297`), `100%` `text_window_sha256` verified.
- Re-anchored `151` rows containing invisible Unicode bidi/format characters via `reanchor_payload_for_clean_text(..., normalize_ws=True)` with `0` remaining Pydantic or span-grounding errors.
- Joined `23` `ct-o7ew` `rescued_p15` overlaps (`559` rescued index rows) and `10,415` sanitized release context entries (`49.62%` `train` context dropout: `3,426 / 6,905`), plus `112` stratified counterfactual `-TTF-`/`-Wstate-` slug-trap prompts.
- Verified `llguidance` `GrammarHelper` compilation for `CoreEnvelopeExtraction` and all 5 `SPECIALIST_MODELS` schemas.

### Stratified `dev_iter` Baseline Comparison (`60` docs: `56` usable across 14 genres + `4` non-usable)

| Candidate | `usable_macro_f1` | `usable_gwet_ac1` | `valid_json` | Schema Errors (Pydantic) | Ungrounded Spans | Throughput | Peak MLX Mem | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `tier1_tfidf_ridge_512tok_cap` | `0.9222` | `0.9231` | n/a | n/a | n/a | `1.339 s` | CPU | `512`-token cap (`2,200` chars); cannot emit `SpanRef`, titles, dates, `is_packet`, or specialist JSON |
| `gemma-4-E2B-it-qat-4bit` (zero-shot, `max_tokens=512`) | `0.0369` | `-0.0093` | `0.9833` | `33` | `2` | `81.13 tok/s` (`0.509 docs/s`) | `3.978 GB` | Inference-only in `fast-gemma4` (no `mlx_lm` / autograd); weak zero-shot V7 codebook adherence (`status_acc=0.5333`, `exact_4tuple=0.0167`) |
| `Qwen3.5-4B-OptiQ-4bit` (zero-shot, `max_tokens=512`) | `0.0768` | `0.0126` | `0.3333` (`20/60`) | `55` | `1` | `83.12 tok/s` (`0.223 docs/s`) | `6.528 GB` | `40/60` hit `length`/loop in unconstrained `topics` array without SFT; higher zero-shot Macro-F1 (`2x` Gemma-4) and trainable via `fast-qwen3` `R2` LoRA |

### Round 1 `R2` LoRA SFT (`qwen35_4b_r2_sft`) & Interim `sealed_temporal_2026` Diagnostic
- **`qwen35_4b_r2_sft` training (`200` optimizer steps, `800` samples, `1,114,431` tokens, `rank=16`, `lora_alpha=32`, `lora_start_layer=16`, `15,237,120` trainable params):**
  - Cross-entropy loss dropped `1.3880 -> 0.3438` (`grad_norm=0.3984`), `212.6 tok/s`, `5,241.98 s` wall time, `18.843 GB` MLX peak (`1.87 GiB` RSS, `18.80 GiB` watchdog physical peak). Adapter saved at `.cache/archive-release/docmeta-v7-student-20261127/adapters/qwen35_4b_r2_sft/final/`.
- **Interim `sealed_temporal_2026` (`384`-doc partial check before cancelling slow run) + TF-IDF reference:**
  - `tier1_tfidf_ridge_512tok_cap` on full `sealed_temporal_2026` (`2,294` usable docs): `usable_macro_f1 = 0.9182`, `usable_gwet_ac1 = 0.9265` in `1.559 s` (confirming clean learnability; no schema/`SpanRef` capability).
  - `qwen35_4b_r2_sft` (`384` docs): `valid_json = 381/384 (99.2%)`, `status_accuracy = 0.9922`, `usable_accuracy = 0.8047`, `usable_macro_f1 = 0.7618`, `usable_gwet_ac1 = 0.7912`, `exact_4tuple_accuracy = 0.6875`, `schema_errors = 3` (all `topics` length loops), `ungrounded_span_errors = 9`.
  - **Root-cause breakdown:** (a) 9 of 14 genres already scored `0.867–1.000` F1, while `48/75` genre errors fell on just two boundary pairs (`witness_biography` SJQ questionnaires vs `truth_in_testimony`: `28` flips; `external_submission_or_comment` private Letters of Support vs `oversight_or_committee_letter`: `20` flips); (b) ungrounded spans came from `congress_gov_doc_title` leaking into `title_span` and minor comma-space date mismatches (`"July 2,2026"`).
- **Round 2 fixes implemented & verified offline (`68/68` tests + `ruff` clean):**
  - Updated `COMPACT_STAGE1_SYSTEM_PROMPT` with explicit SJQ vs Rule XI TTF, private Support Letter vs Oversight Letter, and Channel-1 grounding rules + `prepare` refresh.
  - Added `sanitize_decoded_core_grounding(..., return_audit=True)` with boundary-safe `_find_grounded_slice` (exact + collapsed-whitespace + punctuation-adjacent spacing only, enforcing `[A-Za-z0-9]` edges so `"May 1"` never matches `"May 15"`), `raw_ungrounded_fields` per-row audit persistence, `StudentEvaluationReport.grounding_diagnostics` (`raw_model_ungrounded_docs/rate`, `title_span_recall`, `date_span_recall`, `doc_date_exact_match_rate`), `bounded_core_decoding_schema(max_topics=6)` in `llguidance`, and warm-start `--init-adapter` + `--focus-hard-genres` in `student_train.py` / `scripts/run_docmeta_v7_student.py`.

### Round 2 `R2` LoRA SFT (`qwen35_4b_r2_sft_v2`)
- **Warm-started from `qwen35_4b_r2_sft/final` (`220` optimizer steps, `880` boundary-focused samples, `1,307,656` tokens, `--focus-hard-genres`, `lr=1.0e-4` -> `1.0e-5`, `grad_accum_steps=4`):**
  - Cross-entropy loss converged `0.4447` (step 1) -> `0.2692` (step 180) / **`0.3078`** (step 220, `grad_norm=0.5508`).
  - Throughput & memory: `207.3 tok/s`, `6,306.79 s` wall time, `18.961 GB` MLX peak (`2.17 GiB` RSS, `18.98 GiB` watchdog physical peak). Checkpoints saved cleanly at `.cache/archive-release/docmeta-v7-student-20261127/adapters/qwen35_4b_r2_sft_v2/{step_0110,final}/`.

### Qualification Status (`sealed_temporal_2026` / `ct-hbj1` Readiness)
- **Round 2 `--split dev` eval paused on disk headroom (`26.21 GiB` free `< 35.00 GiB` guardrail):** After `qwen35_4b_r2_sft_v2` completed, `check_local_gpu_preflight(min_free_gib=35.0)` reported `free_disk_gib=26.58` -> `26.21 < 35.00` (active host `VirtualMachine` / `cargo` / `32` swapfiles), so `--split dev` evaluation was held cleanly. `ct-hbj1` remains blocked until `df -h / >= 35 GiB` and `dev` + `sealed_temporal_2026` pass.
- **Eval hygiene & resume sequence once `df -h / >= 35 GiB` (evaluate `--split dev` FIRST; advance to ONE final `sealed_temporal_2026` run only after `dev` passes all gates and healthy `grounding_diagnostics`):**
  1. `env -u PYTHONPATH python3 scripts/archive_watchdog.py --rss-gb 24 --expect-gb 8 --start-available-gb 4 --interval 0.5 -- /Users/mikewolfd/Work/fast-silicon/.venv/bin/python -u scripts/run_docmeta_v7_student.py eval --run-name qwen35_4b_r2_sft_v2 --split dev --lora-adapter /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/docmeta-v7-student-20261127/adapters/qwen35_4b_r2_sft_v2/final --max-tokens 768 --batch-size 16 && .venv/bin/python scripts/run_docmeta_v7_student.py score --run-name qwen35_4b_r2_sft_v2 --split dev`
  2. Only if `dev` passes `>= 0.90` Macro-F1 / AC1 + healthy `grounding_diagnostics`: run `--split sealed_temporal_2026 --run-counterfactual` once and score (`--split sealed_temporal_2026`).

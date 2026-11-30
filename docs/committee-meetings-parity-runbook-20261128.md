# Committee-meeting parity follow-up (ss-ikn9)

**Keep the SpicyRegs `committee-meetings` publication and
`rollup-committee-meetings.yml` active** (06:30 UTC). The Nov 28 parity audit,
against CT release `453351a3a57b…`, is a no-go for retirement. Leave
`ss-ikn9` open through post-recapture verification and consumer cutover.

## Tier 2: replay metadata, not downloads

**Hold merge.** Keep the Tier 2 PR unmerged until the live Iceberg cutover
is coordinated. The nightly `archive-jobs.yml` publish job runs automatically
after capture on `main`. Its current `model/jobs/publish-daily.json` points to
`archive_r1b.meeting_records_mvp_20261105`, where field ID 57 is required.
Before merging, bind the new target with optional field ID 57 in
`publish-daily.json` and the reviewed backfill spec, or have the release
operator set `vars.ARCHIVE_NIGHTLY_DISABLED=true` for the transition. Do not
resume nightly publication or dispatch publish manually against the old target.

The parser keeps the original collection and ordinal for each usable reference.
A missing URL is null, even when the source supplied a description, name,
format or document type. A supplied collection without downloadable addresses
still reports `collection_states.document_urls = 'empty'`. The public
`meetings.document_references` serves these occurrences without a file link.
Parquet and the Explorer MCP retain the full tuple. The current site reader
also carries it, but the hearing page renders the primary label through
`PublicLink`, which hides it for a null URL. Follow up by rendering the label
as plain text without a link and testing that presentation before treating the
site as the consumer replacement.
The existing history rule retains omitted **URLs**, not omitted URL-less
metadata: an ordinal is only an identity within one read.

1. Freeze the production table pins, admitted raw receipts/bodies, and
   unreadable decisions. Select the single predecessor parser version per
   source. In `congress_gov` D4 inputs, inspect each admitted meeting mapping
   (stored body or inline receipt line). Select the record if either
   `meetingDocuments` or `witnessDocuments` is a list containing a mapping
   whose normalized URL (`str(url or "").strip()`) is empty and whose
   `documentType`, `format`, `description` or `name` includes at least one
   nonblank string. Deduplicate by `(record_sha, source)`; pin the selection,
   including the precise receipt positions for inline records and body hashes
   for stored records. The audit's 1,678 missing tuples are not a D4 work count.
2. Replay those inputs with `archive_selective_records.stage_selected_records`.
   Reuse unaffected `congress_gov` and all `house_xml` values after a
   bounded equivalence check, and stamp the resulting rows to their new
   source-specific parser pins. The House pin moves because the nested
   schema is shared; the House extraction is unchanged. Compare rows
   both ways: only the version and newly retained tuples may differ.
   Preserve or requalify unreadable decisions; missing bodies aren't empty
   collections. Do not replay captures or appearances for this metadata fix.
3. Use a **new** Iceberg target with optional field ID 57; the checked-in
   schema does not change existing table metadata. A reviewed compose/replay
   spec and import/producer proof must be bound before dispatch. The existing
   record-only transition in `archive_record_backfill.py` covers a different
   historical change; the generic selective runner refuses stale unselected
   rows, and the current `model/jobs/backfill.json` is not this migration.
   Do not append to the old production table or simply point its old proof
   at the new parser pins.
4. Validate the reused capture generation with
   `capture_backfill_guard.validate_generation` against independent
   per-receipt counts. Require zero violations from `invariants`,
   `model_invariants`, `url_state_invariants`, `profile_completeness`,
   `entity_profile_completeness`, and `relationship_invariants`. Verify the
   added references and unchanged offered URL/edition populations against
   the frozen base. Bind the fresh snapshot and producer proof in the
   publish job. After main validation, dispatch
   `gh workflow run archive-jobs.yml --repo civictechdc/congressional-tech --ref main -f operation=backfill`
   **only if the reviewed backfill spec is bound**. Then use the same workflow
   with `-f operation=publish`; follow the [nightly cause-record procedure](nightly.md#writing-a-cause-record)
   if the definition change stops the staged release.

## Tier 3: exact inputs, no dispatch in this session

The machine-readable ledger is
`.cache/archive-release/ikn9-tier3-dispatch-20261128.json` under the main CT
checkout (SHA-256 `d53c4790842ead1d2e5e9d01c0627ceb5eea91a844eecf9e540a25df07ce7034`).
It records the comparison pin, later CT snapshot, body and receipt identities,
exact URLs and fetch specs:

| Cohort | Reviewed plan |
| --- | --- |
| 1,053 HTML error pages labelled stored | Five exact URL batches of 250/250/250/250/53. A stored 200 HTML error is not an edition. |
| 60 statusless PDFs | One exact batch of 60; fetch the original URL for fresh status and body evidence, not a guessed status for the old receipt. |
| 23 public MODS probes | 22 `gpo_packages` for exact MODS fetch (including `CHRG-119hhrg64459`, which needs corroboration before association); exclude `CHRG-119hhrg64288`, the Sudan hearing, from the `118742` Member Day recovery. |
| 26 meeting detail URLs | The 19 Nov 30–Dec 3 events are all present in later CT release `efd7973e200f…` (338906 still lacks detail proof). 119601 is already `Rescheduled` on Dec 1, and 119453 has room 2220 in that release. 338764/338786/338808 are still absent; Nov 12 frozen capture evidence has a 404 each for 338764 and 338786 and no exact detail attempt for 338808. For 338792 the same evidence has only undated inline records; the later release still shows an older generic title, no `119-s-5289`, and unknown detail state. Obtain fresh raw title and `relatedItems` before blaming parser/SQL. 338794 shows a latest detail attempt of 404, not proof of a current successful read. The priority spec contains those five older gaps and 338906; recompare the rest before spending requests. |

**Dispatch limitation:** CT's `capture-archive.yml` on `main` accepts only
`reconcile_requests`, `reconcile_slice`, and `reconcile_only`. Its normal
seven-day relists are not an exact refresh; `ARCHIVE_CAPTURE_CUTOFF_URLS`
only sets priority (maximum 1,024 URLs per run) and does not override
scope, cooldown, or already-satisfied state. Do not pass these batches to
the reconciliation inputs. An operator must first bind the reviewed
manifest to a direct-only runner in `archive-capture` under
`raw-source-mirror`:

- **Document capture is also blocked by scope:** a static check of
  `model/registries/capture-scope.json` admits 0 of the 1,113 exact
  `www.congress.gov` attachment URLs, even though the pinned URL state
  says `eligible`. Keep the six batches blocked until a separate
  owner-approved scope change is validated. Then use the exact batches,
  normal scope checks, host pacing, direct Fetcher and ReceiptWriter
  (family `documents`). Do not bypass scope or a publisher refusal.
- For GovInfo and Congress.gov, extract `govinfo_mods.fetch_meetings_spec`
  and `congress_gov_meetings.priority_fetch_meetings_spec` (or the full
  `fetch_meetings_spec` after rechecking). For each spec run
  `env -u ZYTE_TOKEN -u FIRECRAWL_API_KEY .venv/bin/python -I -m congress_api.cli.fetch_meetings --spec "$spec" --user-agent congressional-tech-research/1.0 --apply`
  only in the authorized capture environment. Omit `--apply` to inspect
  the plan. Review all per-target outcomes; a successful process alone
  does not certify MODS bodies or event links.
- Pin the new receipts and qualify the bytes and exact associations.
  Publish via `archive-jobs.yml` (`operation=publish`) after the producer
  and release gates. Rerun the parity audit using the new pin and check
  document-bearing events with separate nullable counts and the full
  metadata occurrence multiset.

## Retirement dispositions

- **Bucket D — preserve; not waived.** Keep the SpicyRegs
  `committee_meetings_detail_reads.parquet`, `etl_receipts.parquet` and
  supporting generation/receipt custody. The frozen ledger has **379** reads
  across **255** events and **28** generations: 214 match both selected CT
  body hashes; 144 have a different or unwitnessed body, 20 lack a CT
  meeting, and one has unknown CT state. A re-fetch cannot recreate attempt
  IDs, timestamps, history, or the recorded field states. Keep serving
  this journal until there is a durable consumer path, or separate
  explicit owner approval to retire it. No published attempt is not
  evidence of a list-only event.
- **Wrong sibling jackets — owner waiver, about 1,410 event–jacket
  occurrences.** The Session 2 instruction waives parity for wrong
  Congress.gov sibling attributions only. Do not add those links or count
  them as fixed. Keep genuine co-hosts, unadjudicated pairs and confirmed
  package gaps outside the waiver. A shared date, jacket alone, or the
  existence of a global edition never proves a same-event association.

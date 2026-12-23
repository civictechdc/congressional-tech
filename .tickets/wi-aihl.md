---
id: wi-aihl
status: closed
deps: []
links: []
created: 2026-12-21T14:28:26Z
type: task
priority: 1
assignee: mikewolfd
tags: [archive-release, ci]
---
# Cut over integrated lean architecture branch and seed explorer-live pointer

Keeps Congress Explorer deploys healthy on merge and lets bounded Wave 3 witness and release fixes publish unattended without manual lockfile churn.

## Ordered Cutover Steps
1. Seed viewer-publications/explorer-live.json in R2 (Cache-Control: no-store) for currently live release 8170b55d... BEFORE merging ct-lean/integrated-architecture (70cf8dae) to main, using scripts/publication/publish-explorer-enrichments.py --seed-live-pointer (deploy-pages.yml reads this pointer dynamically on push and exits 1 on HTTP 404).
2. Verify GitHub Actions vars/secrets: vars.SPICYENGINE_SYNC_URL, secrets.SPICYENGINE_SYNC_TOKEN, and vars.SPICYENGINE_ORIGIN (hardcoded 45.55.61.191.sslip.io fallback removed).
3. Pause vars.ARCHIVE_NIGHTLY_DISABLED=true, merge ct-lean/integrated-architecture to main, and wait for validate-explorer.yml to pass.
4. Dispatch archive-jobs.yml -f operation=backfill BEFORE operation=publish (mods:v5 + newly qualified container bodies exceed publish-daily.json's 5,000 cap).
5. Verify 72/72 active entries in model/registries/appearance-overrides.json match selected_appearance_records_raw during dry-run, and add a bounded auto-expiring entry in model/jobs/declared-changes.json to clear Gate 1 for the first post-backfill publish.
6. Confirm live release, Pages deploy, and scheduled workflow pass, then close superseded draft PRs #372-#375 and prune stale Codex worktrees if approved.

## Acceptance Criteria
- explorer-live.json seeded and verified before main push; Pages deploy succeeds on merge.
- Backfill and first post-backfill publish succeed with hard invariants at 0 and 72/72 active overrides matched.
- Follow-up scheduled nightly publish succeeds unattended.


## Notes

**2026-12-22T00:56:38Z**

Main validation 50823427089 and Pages deployment 50823427076 succeeded on 696518dc. One backfill (50830099414) produced 50,055 appearance records from 50,228 inputs, plus 627 meeting records. The 173 House XML parse errors were retained separately. No previously published witness relied on those bodies. PRs #379–#381 repaired source coverage, identity continuity, 132 report titles and missing organization redirects.

PR #382 merged at 94a3bd5c. Main validation 50933983474 passed. All 72 active overrides matched the selected source rows and applied, with 94 replacement rows. The comparison preserved prior witness and person keys. The declaration in model/jobs/declared-changes.json covers 34 groups only against 8170b55d4716 through 2026-12-22 UTC. The separate record pins 105 explanations to 8170b55d4716 → c190b3e667fd. Gate 1 and both browser checks passed in publish 50934211745. Inspect with `gh run view 50934211745 -R civictechdc/congressional-tech`. Do not dispatch a duplicate.

At 00:54 UTC on December 22 the workflow was staging document text. The archive manifest, explorer-live.json and hosted MCP still served 8170b55d4716. Keep nightly publication paused until this run succeeds and all three report c190b3e667fd. Verify the release-specific manifest against the reviewed hashes, query both CHRG-119hhrg64533 witnesses on hosted MCP, then remove ARCHIVE_NIGHTLY_DISABLED and confirm ARCHIVE_CAPTURE_ENABLED remains true. The next scheduled publish remains an acceptance check. Inspect with `gh run list -R civictechdc/congressional-tech -w archive-jobs.yml --event workflow_run -L 3`. For future cutovers, compare the new snapshot with the prior release before dispatch. Serial discovery of separate defects led to 5h 19m in code validation and 2h 12m in stopped publishes.

**2026-12-22T03:34:11Z**

Cutover live. Run 50934211745 attempt 2 passed on 94a3bd5c after the first attempt stopped on a single text read. Verified both the new XML result and the same text hash on retry. The archive manifest, explorer-live.json, hosted MCP and text release agree on c190b3e667fd. The published release matches all 38 reviewed file hashes. Hosted MCP returned both CHRG-119hhrg64533 citations and locators. Verified all three endpoints before removing ARCHIVE_NIGHTLY_DISABLED at 03:31 UTC on December 22 and again afterward. ARCHIVE_CAPTURE_ENABLED remains true. Pages 50963798537 refreshed the static files.

The workflow accepted an absent Explorer catalog and initially left the old one live. Built the missing catalog from the exact release and the previously qualified v42 registry. Verified all 185,518 prepared witness rows, including 13 unassigned statements or record materials linked to a preferred listing. Local fix 3b7fd7ec on codex/wi-aihl-explorer-20261221 keeps their own disclosure keys and withholds the other listing’s identity. The Explorer suite passed 289 tests. The fix has independent review and remains local. Review it for upstream integration. Future publishes still need a matching Explorer build before promotion.

Scheduled capture 50963455554 is the first follow-up. Confirm the unattended publish with `gh run list -R civictechdc/congressional-tech -w archive-jobs.yml --event workflow_run -L 3`, then check the manifest, Explorer and hosted MCP again. Keep the ticket open for that acceptance check. See the local archive-release evidence under wi-aihl-cutover-20261221/rca/rollout-rca.md.

**2026-12-22T04:46:33Z**

Closed superseded draft PRs #372-#375 after verifying #370/#371 fixes are live in c190b3e667fd. Folded local Explorer attribution fix 3b7fd7ec (289/289 tests passing) into the post-cutover hardening PR.

First post-cutover unattended scheduled publish 50967039646 (triggered by capture 50963455554: 1,993 requests, 1,925 captures in 9 batched receipt files; peak 9.62 GiB RSS, 0 link failures) stopped at Gate 1 for two independent causes:
1. Batched-receipt scaling bug in data_only_night.py: _group_reasons scaled caps by batch file count (9 -> floor 50 rows/group, 135/file) instead of receipt record count (~2,000), and added_recording_pages counted unlinked recordings per batch file instead of per (receipt_key, receipt_line). Fixed in data_only_night.py + archive_publish.py in this hardening PR.
2. Duplicate Senate Banking WordPress alias URL (banking.senate.gov/hearings/hearings-protecting-americas-ai-advantage-oversight-of-us-export-controls/, same post ?p=33902 and rel=canonical as the canonical hearing URL) tied on event 338900 and removed 1 redundant committee_page recording match (publisher_link senate:banking120326 remains intact). Tracked in a dedicated follow-up ticket for same-host canonical URL resolution in senate-page-candidates.

Keep wi-aihl open until the next scheduled publish clears unattended after this hardening PR and its code-change release land.

**2026-12-22T18:00:00Z**

PR #386 (symmetric Senate canonical connected components) and cause-record PR #387 promoted release 008428d4271f live in run 51112537873 (1h10m57s, all gates green). Verified live endpoints: manifest.json serves 008428d4271f, hosted MCP /ready serves 008428d4271f (v0.6.7), Pages /archive/ returns HTTP 200, event 338900 preserves page/witness/recording match, 474 CRPT chambers restored (#384), 0 broken live links, and 0 lost witness/person/org keys. ARCHIVE_NIGHTLY_DISABLED is unset and archive_publish automatically clears the completed 008428d4271f cause record on the next run. Keeping open only to confirm tonight's 2026-12-23 03:23 UTC scheduled capture-archive.yml -> archive-jobs.yml run clears unattended via data_only_night.py.

**2026-12-22T18:25:00Z**

Split Step 2 (SpicyEngine sync vars/secrets and live release alignment) to P1 ticket ct-8m30 after live health audit showed SpicyEngine serving 0e457cad6223 (three releases behind 008428d4271f) because SPICYENGINE_ORIGIN / SPICYENGINE_SYNC_URL / SPICYENGINE_SYNC_TOKEN are unset in GitHub Actions and run 51112537873 silently logged no_sync_url skip. wi-aihl remains open until tonight's 2026-12-23 03:23 UTC unattended scheduled publish passes and ct-8m30 resolves Step 2.

**2026-12-23T06:25:00Z**

Unattended scheduled publish 51241405747 (workflow_run on 356b57ca, triggered by scheduled capture 51238071818) succeeded end-to-end and promoted 830eb51d5abc0aea61a0aa0b5726e245c28d653abc5336765b1d2468a8a2543d live at 2026-12-23T06:02:51Z. data_only_night.py automatically cleared all 58 groups across 2,068 new receipt records from 9 batch receipts with reasons=[], link_rule.ok=true, and 0 lost witness/person/organization keys. Live manifest.json, derived/body_text/current.json, and hosted MCP /ready (v0.6.7) all agree on 830eb51d5abc, and Step 17's non-silent SpicyEngine drift probe (PR #390) fired cleanly. Closing wi-aihl; host-side SpicyEngine corpus alignment continues under ct-8m30.

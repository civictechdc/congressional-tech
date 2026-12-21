---
id: wi-aihl
status: open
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


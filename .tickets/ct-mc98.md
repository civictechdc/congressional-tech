---
id: ct-mc98
status: in_progress
deps: []
links: []
created: 2026-12-13T00:24:35Z
type: bug
priority: 2
assignee: mikewolfd
---
# Reconcile witness references, hearing sessions and reviewed testimony

The Explorer audit treats Senate directory references as missing appearances. Misread headings, abbreviated affiliations, duplicate cohost listings and substitutions confuse testimony with speaker history. Reconcile the input parser, registry and released profiles at the original listing level.

## Acceptance Criteria

Keep original evidence and dates. Link only corroborated speakers. Separate postponed notices from participation and distinguish a document author from the speaker. Verify affected records in the native archive and desktop and mobile browser.


## Notes

**2026-12-21T14:28:26Z**

Probe progress on unmerged branch ct-lean/integrated-architecture (code HEAD 70cf8dae): extracted witness_credentials.py + MODS-scoped testimony parsing fixes (3e32dbd9), added record-SHA-bound model/registries/appearance-overrides.json (80 entries: 72 active, 8 unsafe.csv links held_pending_identity_review) applied via effective-appearance-records.sql without altering append-only Iceberg schemas (8086be8e, 7b4b9f68), and decoupled audit policy hashing to semantic ct-witness-ownership-audit/1 (06781b4e). Verified with offline/loopback/site suites and Neon APPROVE (70cf8dae). Keep in_progress until Wave 3 live publish, 72/72 active-override match verification against selected_appearance_records_raw, and desktop/mobile browser review complete.

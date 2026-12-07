---
id: ct-dcu6
status: closed
deps: []
links: [ct-q4r3]
created: 2026-12-04T20:45:20Z
type: task
priority: 2
assignee: mikewolfd
tags: [mcp, search, migration]
---
# Migrate Congress Explorer full-text search entirely to search_docs and retire search_text

Use search_docs as the sole public MCP tool for searching document and caption content. Today the same Cloudflare release advertises search_text even when its SQLite index is unavailable and search_docs can return the passage. This supersedes the earlier proposal to keep a public compatibility alias. search_documents serves metadata lookup; read_section opens a hit.

## Design

Inventory hosted and local registrations, callers, caption and filter support, citation reopening, and release tooling. Move supported workflows to search_docs, migrate first-party clients and document the change for external clients. Retire the old registration, wrappers, and SQLite provisioning that have no other consumers; check shared transcript and citation readers before removing dependencies.

## Acceptance Criteria

1. The published Cloudflare tools/list and supported local profiles advertise search_docs for full-text search and omit search_text, including aliases. 2. A natural document question returns a passage that reopens on the same release. Verify exact phrase matching and supported filters, plus a timestamped caption hit with a reopenable citation when caption data is available; disclose unavailable coverage on releases without it. 3. Update discovery, skills, examples, health checks and tests so clients use the working tool. Verify a local installation has a documented search configuration. 4. Record the deployed release and live readback, and identify any legacy index components retained for other consumers.

Run the postal attachment and East Palestine passage controls through search_docs and reopen their returned readings. Use the same keys and release for the regression checks when retiring search_text. [Audit evidence](/Users/mikewolfd/Work/artifacts/civic-evidence-audit-20261204/evidence/congress-ticket-reconciliation.md)

## Notes

**2026-12-07T04:40:00Z**

Retired `search_text` from `TOOL_NAMES`, `server.py`, `api_surface.py`, `reader.py`, `prompt_contract.py`, `validation.py`, `cli.py`, `README.md`, `cloudflare/README.md`, and `skills/explore-congress/SKILL.md` (+ synced `web/skills/explore-congress/SKILL.md`).
- Retained shared index fast-path helpers (`indexed_document_text`, `indexed_caption_text`, `resolve_index_citation`, `TextIndex`) for `get_document(section='text')`, `get_transcript`, and `resolve_citation` when a local release carries a retained text index.
- Documented local `CONGRESS_MCP_SEARCH_ORIGIN=https://spicyengine.45.55.61.191.sslip.io` configuration for `search_docs`, `read_section`, and `docs_health`.
- Verified `explorer-mcp` full lane (`274 passed, 4 skipped`) and Cloudflare gateway tests (`16/16 passed`). Deployed to `https://congress-explorer-mcp.mdeeb.workers.dev/mcp` and verified live via `smoke.py --require-archive-search` + East Palestine and postal attachment `search_docs` -> `read_section` round-trips.


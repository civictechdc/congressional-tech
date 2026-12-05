---
id: c3p-19ma
status: open
deps: []
links: []
created: 2026-12-05T15:04:20Z
type: task
priority: 2
assignee: mikewolfd
tags: [archive-release, body-text]
---
# Make the retained Senate Banking Word statements searchable by body text

The official staged text export for 30c1526a9692 includes extracted text for all 217 added PDFs. All 19 added Word originals are archived documents, but none selected a text parser or appeared in the body-text export. The inventory and exact SHA-256 values are in approved-publication/archive/statement-text-coverage.json under the December 5 release review cache. For example, 07c83577a073bd17b8e978ebaed025084cad49c4ad3cd4f44d752b84b2f06c2e contains Chairman Crapo’s opening remarks. Deferred from the approved archive.

## Acceptance Criteria

Use the retained originals and the normal text selection pipeline. Preserve document identity and existing citations, expose supported Word text in the search export, and report any explicitly unreadable or unsupported files. Demonstrate one real phrase lookup.

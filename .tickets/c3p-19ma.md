---
id: c3p-19ma
status: closed
deps: []
links: [cbwt-816w]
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

## Notes

**2026-12-05T17:21:16Z**

The candidate exposed a second failure while checking existing citations. Old configuration-bound bookmarks returned HTTP 409 for unchanged title-only controls, including the Grayson Fusion record and a House witness biography. The fix and the prior 19 Word bookmarks are tracked together here. Before-fix HTTP evidence is in search/qualifying-unselected-before under the review cache.

**2026-12-05T17:26:25Z**

Fixed and verified in the private candidate. All 19 retained originals produced body text matching an independent Word reader. The full native text export b4191ff50f9a901bceee5656e10abe311ce24983ef62a7f89486127b37fa3b3d adds exactly 19 rows and preserves all 320,020 previous rows. The archive gate passed against 30c1526a9692. Actual private SpicyEngine searches found both body-only phrases. The 19 old Word record links, three unchanged title-only controls, and sampled PDF page and passage links all passed. The final public readback confirmed the same live archive and text pointers. Publication is pending owner approval. [Release review](../docs/reviews/2026-12-05-banking-word-text.md).

**2026-12-05T21:15:42Z**

The Banking text export b4191ff50f9a and search revision 697e3c949a3e went live on archive 30c1526a9692. The two phrase checks, all 19 saved Word bookmarks, 11 historical PDF citations and post-switch integration passed. See docs/releases/2026-12-05-30c1526a9692-word-text-v15.md and https://github.com/mikewolfd/spicy-regs/actions/runs/47560331899.

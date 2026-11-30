---
id: ct-l8qt
status: closed
deps: []
links: [ct-w0v2]
created: 2026-11-30T17:19:14Z
type: bug
priority: 2
assignee: mikewolfd
tags: [archive, recovery, search]
---
# Merge the verified HTML aliases for the July 2011 Veterans Affairs hearing

The July 25 hearing appears three times in SpicyEngine. The two HTML records 14946bc580b06c00 and 0e998b2ff7be1827 point to the same recovered URL and identical bytes. Apply the existing duplicate_of review to this pair. Preserve the GovInfo PDF d7137da7d1d792be as its own edition.

Evidence: /Users/mikewolfd/Work/spicy-stack/output/spicyengine-hearing-duplicates-20261130/RCA.md

## Acceptance Criteria

A candidate export contains one HTML transcript and the separate PDF. Both historic archive keys resolve to the transcript. Both recovery decisions and the published-hearing classification survive. Check existing Engine record and passage links for both IDs, including the cited text, and resolve any broken links before release.


## Notes

**2026-11-30T17:28:31Z**

Staged the reviewed duplicate_of decision in model/jobs/inputs/document-review-ct-l8qt-20261130.jsonl. The bounded native candidate 3e3c886c6cf7f13fe192f6df932e1dfca700637cbf515ce4ebe16442ef9a8e0c resolves both HTML archive keys to 14946bc580b06c00, retains the published-hearing kind and family and two recovery rows, and preserves the GovInfo PDF and both different-byte Krish controls as separate documents. Evidence and reproduction are in the primary checkout under .cache/archive-release/ct-l8qt-20261130. Exact Engine record and passage compatibility still gates release.

**2026-11-30T17:46:35Z**

Accepted for the local scope on 2026-11-30. Native archive candidate 3e3c886c6cf7f13fe192f6df932e1dfca700637cbf515ce4ebe16442ef9a8e0c maps 0e998b2ff7be1827 and 14946bc580b06c00 to the canonical 14946bc580b06c00 transcript, preserves both recovery decision IDs and the published-hearing kind and family, and keeps the GovInfo PDF and both different-byte Krish controls distinct. Archive and search handoff evidence: /Users/mikewolfd/Work/congressional-tech/.cache/archive-release/ct-l8qt-20261130/archive-verification.json. The updated local Engine returned HTTP 200 on the nine literal historical record, passage and page links. Both HTML citations returned the same text at characters 87983 through 89914, the unverified revision returned HTTP 409, and the default search passed in Chromium at 390 px. Engine evidence: /Users/mikewolfd/Work/spicy-stack/output/spicyengine-hearing-group-20261130/replay-result.json. Review staging, archive export and Engine verification ran locally. Public release remains a separate authorized operation.

---
id: ct-wkfh
status: closed
deps: []
links: [ct-o2pr]
created: 2026-11-30T17:19:14Z
type: feature
priority: 2
assignee: mikewolfd
tags: [archive, search, spicyengine]
---
# Publish verified hearing identity with searchable document editions

Reuse the event and hearing-package relationships established for hearing pages in ct-o2pr. Verify the relationship for the committee HTML transcript and GovInfo package CHRG-112hhrg68455, and expose it in prepared search data.

Evidence: /Users/mikewolfd/Work/spicy-stack/output/spicyengine-hearing-duplicates-20261130/RCA.md

## Acceptance Criteria

The July 25, 2011 hearing PDF and HTML have the same verified hearing identifier and distinct edition IDs and source links. Document the supporting evidence and demonstrate that a similarly titled unrelated hearing and unresolved records remain independently searchable.


## Notes

**2026-11-30T17:19:14Z**

Consumer ticket in the Spicy Stack tracker: ss-46dr. Its hearing-card acceptance depends on this producer output.

**2026-11-30T17:32:24Z**

Local bounded archive replay verified one July 25 hearing group with distinct GovInfo PDF and committee HTML editions. Both historical HTML keys resolve. The merged row exposes the lowercase key as an alias. The producer emits the historical Engine citation version on the verified canonical HTML and PDF when the text and page offsets match. The May 3 hearing and the same-title HTML control retain independent selected rows. See docs/measurements/2026-11-30-reviewed-hearing-editions.md. The focused producer and passage suites passed 48 tests.

**2026-11-30T17:46:35Z**

Accepted the local producer and consumer replay at combined Congressional Tech commit b30cd39d. The same verified hearing ID connects the distinct Committee HTML and GovInfo PDF editions. The producer retained other titles as independent records, preserved the candidate text and page maps, and produced identical shards on rerun. The built Engine wheel resolved nine literal historical record, passage and page URLs and refused the unverified version. See /Users/mikewolfd/Work/spicy-stack/output/spicyengine-hearing-group-20261130/replay-result.json.

---
id: ct-vckc
status: in_progress
deps: []
links: [ct-wxn9]
created: 2026-12-05T18:30:24Z
type: bug
priority: 1
assignee: mikewolfd
tags: [archive-release, word, renditions]
---
# Keep unrelated hearing statements separate when Word and PDF filenames match

In frozen archive 30c1526a9692 six retained Word originals are shown under another hearing document as a format alternate. Identical directory and filename stems link the sources through same_stem, even when committee listings and dated statements identify different proceedings. Grassley, Gover, Washburn, Weahkee, Roubideaux and Holtz-Eakin are independently confirmed. The Pallone PDF and Word original are a verified positive control. Frozen evidence is in .cache/archive-release/reviews/cbwt-816w/alternates/.

## Acceptance Criteria

Use the retained pairs to reproduce and reject the six false associations, keep the verified equivalent pair and unrelated existing citations, exercise the normal native grouping path and quantify other affected groups. Production archive changes require separate review.


## Notes

**2026-12-05T18:40:21Z**

The full frozen fallback census identified 725 eligible directory-and-stem groups in retained grouping evidence. A disjoint-listing rule would also separate five numbered House Rules bill print/XML pairs. The narrower correction excludes generic unnumbered testimony/statement stems only in the filename fallback. It selects exactly six pairs. Explicit publisher items still join, and the dated Pallone statement remains together. Three native regression cases failed before the change, with both positive controls passing. Afterward all 30 focused grouping and registry tests passed. A separate full 30c replay uses the exact release code with only the registry and SQL change; its result and live gate are tracked here.
